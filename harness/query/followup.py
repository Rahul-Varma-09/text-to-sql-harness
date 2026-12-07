"""Follow-ups (P3.9, the L0 lane): the small model writes the change a follow-up makes to the
previous query (an ``IRDelta``), following the pinned ``query-ir-delta`` skill; the memory
module merges it, and ``validate_ir`` checks the result. Merge and validation errors go back
to the model as repair turns (``QUERY_REPAIR_MAX``), as in IR generation (P3.4).

The model sees the previous question and its query, the follow-up, and what retrieval found
for the follow-up (members it names that the previous query didn't use, like
``vehicles.vehicle_type`` in "now by vehicle type"). It can also answer that the follow-up
is really a new question (route it to L1) or can't be answered."""

import json
import logging
from datetime import date
from enum import StrEnum
from typing import Final, Literal

from pydantic import JsonValue, ValidationError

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
from harness.memory import IRDelta, MergeError, merge
from harness.observability import Tracer
from harness.query.generate import repair_prompt, structured_schema
from harness.query.retrieval import Retrieval
from harness.query.validate import IRIssue, validate_ir
from harness.skills import SkillText

log = logging.getLogger(__name__)

PURPOSE: Final = "ir_delta"


class FollowUpStatus(StrEnum):
    OK = "ok"
    NEW_QUESTION = "new_question"
    """Not a change to the previous query: answer it as a new question (L1)."""
    CANNOT_ANSWER = "cannot_answer"
    INVALID = "invalid"
    FAILED = "failed"


class FollowUp(CoreModel):
    status: FollowUpStatus
    ir: QueryIR | None = None
    delta: IRDelta | None = None
    changes: tuple[str, ...] = ()
    reason: str = ""
    issues: tuple[IRIssue, ...] = ()
    attempts: int
    skill: str
    skill_hash: str
    model: str | None = None


class _Answer(CoreModel):
    status: Literal["ok", "new_question", "cannot_answer"]
    reason: str
    delta: IRDelta | None


RESPONSE_SCHEMA: Final = structured_schema(_Answer)


class DeltaGenerator:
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
        follow_up: str,
        base_question: str,
        base_ir: QueryIR,
        retrieval: Retrieval,
        model: SemanticModel,
        *,
        today: date,
        principal: Principal | None = None,
        session_id: str | None = None,
    ) -> FollowUp:
        with self._tracer.stage("ir_delta", principal=principal, session_id=session_id) as span:
            result = await self._generate(
                follow_up, base_question, base_ir, retrieval, model, today
            )
            span.set_attribute("t2s.ir.status", result.status.value)
            span.set_attribute("t2s.ir.attempts", result.attempts)
            span.set_attribute("t2s.skill", result.skill)
            return result

    async def _generate(
        self,
        follow_up: str,
        base_question: str,
        base_ir: QueryIR,
        retrieval: Retrieval,
        model: SemanticModel,
        today: date,
    ) -> FollowUp:
        messages = [
            LlmMessage(
                role="user",
                content=self.prompt(follow_up, base_question, base_ir, retrieval, today),
            )
        ]
        issues: tuple[IRIssue, ...] = ()
        response: LlmResponse | None = None
        for attempt in range(1, self._repair_max + 2):
            try:
                response = await self._llm.complete(self.request(messages))
                if response.stop_reason not in {"end_turn", "stop_sequence"}:
                    raise ValueError(f"unusable response: stop reason {response.stop_reason}")
                answer = _Answer.model_validate_json(response.text)
            except (HarnessError, ValidationError, ValueError) as exc:
                log.warning("follow-up delta failed: %s", exc)
                return self._result(FollowUpStatus.FAILED, attempt, response, reason=str(exc))
            if answer.status != "ok":
                return self._result(
                    FollowUpStatus(answer.status), attempt, response, reason=answer.reason.strip()
                )
            feedback: str
            if answer.delta is None:
                feedback = "status is ok but there is no delta: give the change as a delta."
            else:
                try:
                    merged = merge(base_ir, answer.delta)
                except MergeError as exc:
                    feedback = f"The change can't be applied: {exc}. Fix the delta."
                else:
                    found = validate_ir(merged.ir, model, max_rows=self._max_rows)
                    issues = tuple(i for i in found if i.severity == "error")
                    if not issues:
                        return self._result(
                            FollowUpStatus.OK,
                            attempt,
                            response,
                            ir=merged.ir,
                            delta=answer.delta,
                            changes=merged.changes,
                            reason=answer.reason.strip(),
                            issues=tuple(found),
                        )
                    feedback = repair_prompt(issues).replace(
                        "The query has problems.", "The merged query has problems."
                    )
            messages += [
                LlmMessage(role="assistant", content=response.text),
                LlmMessage(role="user", content=feedback),
            ]
        return self._result(
            FollowUpStatus.INVALID,
            self._repair_max + 1,
            response,
            reason="The follow-up still didn't make a valid query after every repair turn.",
            issues=issues,
        )

    def _result(
        self,
        status: FollowUpStatus,
        attempts: int,
        response: LlmResponse | None,
        **fields: object,
    ) -> FollowUp:
        return FollowUp.model_validate(
            {
                "status": status,
                "attempts": attempts,
                "skill": self._skill.ref,
                "skill_hash": self._skill.content_hash,
                "model": response.model if response else None,
                **fields,
            }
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

    def prompt(
        self,
        follow_up: str,
        base_question: str,
        base_ir: QueryIR,
        retrieval: Retrieval,
        today: date,
    ) -> str:
        current: dict[str, JsonValue] = base_ir.model_dump(mode="json", exclude_defaults=True)
        return "\n".join(
            [
                f"Today: {today.isoformat()}",
                f"Row limit: {self._max_rows}",
                f"Previous question: {base_question}",
                f"Previous query: {json.dumps(current, ensure_ascii=False, sort_keys=True)}",
                f"Follow-up: {follow_up}",
                "",
                "Semantic layer (for the follow-up):",
                retrieval.text or "(nothing found)",
            ]
        )
