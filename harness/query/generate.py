"""IR generation (P3.4): the small model writes a QueryIR for a question from what retrieval
found, following the pinned ``query-ir-generation`` skill. The answer is structured output
(a JSON schema derived from QueryIR) and is checked by ``validate_ir``; when the check finds
errors, they go back to the model in another turn, up to ``QUERY_REPAIR_MAX`` times."""

import copy
import json
import logging
from datetime import date
from enum import StrEnum
from typing import Any, Final, Literal

from pydantic import BaseModel, JsonValue

from harness.core import (
    CoreModel,
    HarnessError,
    LlmClient,
    LlmMessage,
    LlmRequest,
    LlmResponse,
    LlmTier,
    Principal,
    QueryIR,
    SemanticModel,
)
from harness.observability import Tracer
from harness.query.retrieval import Retrieval
from harness.query.router import PreviousTurn
from harness.query.validate import IRIssue, parse_ir
from harness.skills import SkillText

log = logging.getLogger(__name__)

PURPOSE: Final = "ir_generation"


class GenerationStatus(StrEnum):
    OK = "ok"
    CANNOT_ANSWER = "cannot_answer"
    """The model found no member that measures what is asked."""
    INVALID = "invalid"
    """Still failing validation after every repair turn."""
    FAILED = "failed"
    """The call itself failed (error, cut off, refused)."""


class Generation(CoreModel):
    status: GenerationStatus
    ir: QueryIR | None = None
    reason: str = ""
    issues: tuple[IRIssue, ...] = ()
    """For ``ok``: warnings (uncertified metrics); for ``invalid``: the last errors."""
    attempts: int
    skill: str
    """``name@version`` of the skill followed."""
    skill_hash: str
    model: str | None = None


class _Answer(CoreModel):
    status: Literal["ok", "cannot_answer"]
    reason: str
    query: QueryIR | None


# ------------------------------------------------------------------ response schema

_SUPPORTED_FORMATS: Final = frozenset(
    {"date-time", "time", "date", "duration", "email", "hostname", "uri", "ipv4", "ipv6", "uuid"}
)
_DROPPED: Final = frozenset(
    {
        "title",
        "default",
        "discriminator",
        "pattern",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "uniqueItems",
    }
)
"""Keywords structured outputs don't take; ``parse_ir`` checks what they said afterwards."""


def _strict(node: Any) -> Any:
    if isinstance(node, list):
        return [_strict(n) for n in node]
    if not isinstance(node, dict):
        return node
    out: dict[str, Any] = {}
    for key, value in node.items():
        if key in _DROPPED or (key == "format" and value not in _SUPPORTED_FORMATS):
            continue
        out["anyOf" if key == "oneOf" else key] = _strict(value)
    if out.get("type") == "object" and "properties" in out:
        out["additionalProperties"] = False
        out["required"] = list(out["properties"])  # every field written out
    return out


def structured_schema(model: type[BaseModel]) -> dict[str, JsonValue]:
    """A pydantic model's JSON schema, reduced to what structured outputs accept: unsupported
    keywords dropped, ``oneOf`` as ``anyOf``, every object closed and fully required."""
    schema: dict[str, JsonValue] = _strict(copy.deepcopy(model.model_json_schema()))
    return schema


def response_schema() -> dict[str, JsonValue]:
    """The IR generation answer's schema."""
    return structured_schema(_Answer)


RESPONSE_SCHEMA: Final = response_schema()


# ------------------------------------------------------------------ generator


class IRGenerator:
    def __init__(
        self,
        llm: LlmClient,
        skill: SkillText,
        *,
        max_tokens: int,
        repair_max: int,
        max_rows: int,
        tracer: Tracer | None = None,
    ) -> None:
        self._llm = llm
        self._skill = skill
        self._max_tokens = max_tokens
        self._repair_max = repair_max
        self._max_rows = max_rows
        self._tracer = tracer or Tracer("query")

    async def generate(
        self,
        retrieval: Retrieval,
        model: SemanticModel,
        *,
        today: date,
        previous: PreviousTurn | None = None,
        principal: Principal | None = None,
        session_id: str | None = None,
    ) -> Generation:
        with self._tracer.stage(
            "ir_generation", principal=principal, session_id=session_id
        ) as span:
            result = await self._generate(retrieval, model, today, previous)
            span.set_attribute("t2s.ir.status", result.status.value)
            span.set_attribute("t2s.ir.attempts", result.attempts)
            span.set_attribute("t2s.skill", result.skill)
            return result

    async def _generate(
        self,
        retrieval: Retrieval,
        model: SemanticModel,
        today: date,
        previous: PreviousTurn | None,
    ) -> Generation:
        messages = [LlmMessage(role="user", content=self.prompt(retrieval, today, previous))]
        issues: tuple[IRIssue, ...] = ()
        response: LlmResponse | None = None
        for attempt in range(1, self._repair_max + 2):
            try:
                response = await self._llm.complete(self.request(messages))
                if response.stop_reason not in {"end_turn", "stop_sequence"}:
                    raise ValueError(f"unusable response: stop reason {response.stop_reason}")
                data = json.loads(response.text)
            except (HarnessError, ValueError) as exc:  # JSONDecodeError is a ValueError
                log.warning("IR generation call failed: %s", exc)
                return self._result(GenerationStatus.FAILED, attempt, response, reason=str(exc))
            answer = data if isinstance(data, dict) else {}
            if answer.get("status") == "cannot_answer":
                return self._result(
                    GenerationStatus.CANNOT_ANSWER,
                    attempt,
                    response,
                    reason=str(answer.get("reason", "")).strip(),
                )
            checked = parse_ir(answer.get("query"), model, max_rows=self._max_rows)
            if checked.ok and checked.ir is not None:
                return self._result(
                    GenerationStatus.OK,
                    attempt,
                    response,
                    ir=checked.ir,
                    reason=str(answer.get("reason", "")).strip(),
                    issues=checked.issues,
                )
            issues = checked.errors
            messages += [
                LlmMessage(role="assistant", content=response.text),
                LlmMessage(role="user", content=repair_prompt(issues)),
            ]
        return self._result(
            GenerationStatus.INVALID,
            self._repair_max + 1,
            response,
            reason="The query still had errors after every repair turn.",
            issues=issues,
        )

    def _result(
        self,
        status: GenerationStatus,
        attempts: int,
        response: LlmResponse | None,
        *,
        ir: QueryIR | None = None,
        reason: str = "",
        issues: tuple[IRIssue, ...] = (),
    ) -> Generation:
        return Generation(
            status=status,
            ir=ir,
            reason=reason,
            issues=issues,
            attempts=attempts,
            skill=self._skill.ref,
            skill_hash=self._skill.content_hash,
            model=response.model if response else None,
        )

    def request(self, messages: list[LlmMessage]) -> LlmRequest:
        return LlmRequest(
            tier=LlmTier.SMALL,
            purpose=PURPOSE,
            system=self._skill.instructions,
            messages=tuple(messages),
            max_tokens=self._max_tokens,
            response_schema=RESPONSE_SCHEMA,
        )

    def prompt(self, retrieval: Retrieval, today: date, previous: PreviousTurn | None) -> str:
        lines = [
            f"Today: {today.isoformat()}",
            f"Row limit: {self._max_rows}",
        ]
        if previous is not None:
            lines.append(f"Previous question: {previous.question}")
        lines += [
            f"Question: {retrieval.question}",
            "",
            "Semantic layer:",
            retrieval.text or "(nothing found)",
        ]
        return "\n".join(lines)


def repair_prompt(issues: tuple[IRIssue, ...]) -> str:
    lines = ["The query has problems. Fix them and answer again with the whole JSON."]
    for issue in issues:
        hint = f" Did you mean: {', '.join(issue.suggestions)}?" if issue.suggestions else ""
        where = issue.path or "query"
        lines.append(f"- {where}: {issue.message}{hint}")
    return "\n".join(lines)
