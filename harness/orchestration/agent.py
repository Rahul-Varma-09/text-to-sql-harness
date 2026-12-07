"""The agent runtime loop (P9.3): the only LLM loop in the system, run as a task kind on the
governed path, inside hard limits.

**A turn** is one model call (frontier tier, structured output) and at most one action:

- ``call_tool``: a tool from the agent's catalogue, through ``TaskContext.call`` (the gateway,
  with the task's own token: checked, budgeted, audited);
- ``read_board``: the task board, **scoped** to what the task's principal may see (its own
  tasks, those run for it, and their children);
- ``finish``: the answer.

The result of each action goes back to the model as the next message; the thought behind each
turn is posted to the task board as a note, so a person can follow the plan.

**Limits** (all from the envelope's ``Budget`` and AGENT_* settings):

- steps: at most ``max_steps`` turns (so at most that many tool calls), plus the one wrap-up
  turn below;
- tokens: input and output tokens are summed over the task; a turn whose prompt wouldn't fit in
  what's left of ``max_input_tokens`` isn't started (estimated at AGENT_CHARS_PER_TOKEN, and at
  least the last turn's input, which the next resends), nor
  one past ``max_output_tokens``;
- time: a turn isn't started within AGENT_DEADLINE_MARGIN_S of the deadline;
- the **circuit breaker**: AGENT_BREAKER_FAILURES failures in a row (a tool refused or failed, a
  model answer that isn't a usable action) or the same tool call AGENT_REPEAT_LIMIT times stops
  the task; a token that is revoked or expired (the kill switch) or a tool budget used up stops
  it at once.

**Final answers** may be held to a ``finish_check`` (the Growth Advisor's: every suggestion has
a test design): one that fails it is sent back, a failure like any other.

**Partial answers.** Stopped early, the task still answers, ``partial=True``, with what it found:
one wrap-up turn (its answer held to the same check) when AGENT_FINAL_RESERVE_TOKENS of input
are left for it (the model may only finish), otherwise an answer assembled from the
observations so far. The output says why it stopped, its steps and token use, and every tool it
called.
"""

import json
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Final, Literal, Protocol

from pydantic import Field, JsonValue, ValidationError

from harness.core import (
    Clock,
    CoreModel,
    HarnessError,
    LlmClient,
    LlmMessage,
    LlmRequest,
    LlmTier,
    Principal,
    TaskEnvelope,
    TaskResult,
)
from harness.governance import Decision, Reason, ToolDescription
from harness.orchestration.in_process import TaskContext, TaskHandler

log = logging.getLogger(__name__)

Action = Literal["call_tool", "read_board", "finish"]
FATAL: Final = frozenset({Reason.TOKEN_INVALID, Reason.TOKEN_REVOKED, Reason.TOKEN_EXPIRED})
"""The task's token is dead (revoked, the kill switch, expired): nothing more can run."""

STEP_SCHEMA: Final[dict[str, JsonValue]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["thought", "action", "tool", "arguments_json", "answer"],
    "properties": {
        "thought": {"type": "string"},
        "action": {"type": "string", "enum": ["call_tool", "read_board", "finish"]},
        "tool": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "arguments_json": {"anyOf": [{"type": "string"}, {"type": "null"}]},
        "answer": {"anyOf": [{"type": "string"}, {"type": "null"}]},
    },
}


class AgentStep(CoreModel):
    thought: str
    action: Action
    tool: str | None = None
    arguments_json: str | None = None
    answer: str | None = None


class BoardReader(Protocol):
    """The task board, as an agent reads it: scoped to a principal."""

    def tasks(self, *, for_: Principal | None = None) -> Sequence[Any]: ...


FinishCheck = Callable[[str], str | None]
"""Why a final answer can't be accepted (None: it can)."""


class AgentProfile(CoreModel):
    """One kind of agent: what it is told, which tools it may use, how it calls the model."""

    kind: str = Field(pattern=r"^agent\.[a-z][a-z0-9_]*$")
    purpose: str = Field(min_length=1)
    """The LLM purpose its calls are traced and recorded under."""
    instructions: str = Field(min_length=1)
    """Its role and method (an agent's skill, P9.4)."""
    tools: tuple[str, ...] = ()
    """Tool names it may call (further narrowed by the envelope's scopes)."""
    turn_max_tokens: int = Field(gt=0)
    tier: LlmTier = LlmTier.FRONTIER


@dataclass(frozen=True)
class AgentLimits:
    """AGENT_* settings."""

    breaker_failures: int
    repeat_limit: int
    chars_per_token: float
    observation_chars: int
    final_reserve_tokens: int
    deadline_margin_s: float


@dataclass
class _Run:
    envelope: TaskEnvelope
    messages: list[LlmMessage]
    steps: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    last_input: int = 0
    """The last turn's input tokens: the next turn resends all of it, and more."""
    failures: int = 0
    calls: dict[str, int] = field(default_factory=dict)
    tools_called: list[dict[str, JsonValue]] = field(default_factory=list)
    observations: list[str] = field(default_factory=list)
    stopped: str | None = None


class AgentRuntime:
    def __init__(
        self,
        profile: AgentProfile,
        llm: LlmClient,
        catalogue: Sequence[ToolDescription],
        board: BoardReader,
        clock: Clock,
        limits: AgentLimits,
        *,
        finish_check: FinishCheck | None = None,
    ) -> None:
        """``finish_check``: what a final answer must satisfy; it returns why one doesn't
        (sent back to the model, counted as a failure), or None to accept it."""
        self.profile = profile
        self._finish_check = finish_check
        self._llm = llm
        self._catalogue = {d.name: d for d in catalogue}
        self._board = board
        self._clock = clock
        self._limits = limits

    def handler(self) -> TaskHandler:
        """The task handler that runs this agent (register it under ``profile.kind``)."""
        return self.run

    # -------------------------------------------------------------- prompt

    def tools_for(self, envelope: TaskEnvelope) -> list[ToolDescription]:
        """The profile's tools the envelope's scopes and its principal's roles allow, by name."""

        def scoped(name: str) -> bool:
            return any(
                s == name or (s.endswith(".*") and name.startswith(s[:-1])) for s in envelope.scopes
            )

        roles = envelope.principal.roles
        return [
            self._catalogue[n]
            for n in sorted(self.profile.tools)
            if n in self._catalogue
            and scoped(n)
            and roles.intersection(self._catalogue[n].roles)  # a tool its roles may call
        ]

    def system(self, envelope: TaskEnvelope) -> str:
        tools = self.tools_for(envelope)
        lines = [
            self.profile.instructions.strip(),
            "",
            "## How you work",
            "",
            "Each turn, answer with JSON: a short `thought` (shown to the people following the "
            "task), then one `action`:",
            "- `call_tool`: set `tool` and `arguments_json` (the arguments as a JSON object "
            "string); the result comes back next turn.",
            "- `read_board`: see your tasks and their children on the task board.",
            "- `finish`: set `answer`, complete and self-contained.",
            "Leave the fields an action doesn't use null. You have "
            f"{envelope.budget.max_steps} turns at most; finish as soon as you can answer.",
            "",
            "## Tools",
        ]
        for t in tools:
            schema = json.dumps(t.input_schema.get("properties", {}), separators=(",", ":"))
            lines.append(f"- `{t.name}`: {t.summary} Arguments: {schema}")
        if not tools:
            lines.append("(none: answer from what you are given)")
        return "\n".join(lines)

    # -------------------------------------------------------------- the loop

    async def run(self, envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
        task = envelope.inputs.get("task") or envelope.inputs.get("question") or ""
        brief = json.dumps(dict(envelope.inputs), ensure_ascii=False, default=str)
        run = _Run(
            envelope=envelope,
            messages=[LlmMessage(role="user", content=f"Your task: {task}\n\nInputs: {brief}")],
        )
        system = self.system(envelope)
        while run.stopped is None:
            if (why := self._limit(run, system)) is not None:
                run.stopped = why
                break
            step = await self._turn(run, system, finishing=False)
            if step is None:
                continue  # a failed turn: counted, the breaker decides
            await ctx.note(step.thought or step.action, kind="plan")
            if step.action == "finish":
                problem = self._check(step.answer or "")
                if problem is None:
                    return self._result(run, step.answer or "", partial=False)
                run.failures += 1
                self._observe(run, "finish", f"Your answer was refused: {problem}")
                continue
            if step.action == "read_board":
                self._observe(run, "read_board", self._read_board(envelope))
                continue
            await self._call(run, ctx, step)
        return await self._partial(run, system, ctx)

    def _check(self, answer: str) -> str | None:
        if not answer.strip():
            return "the answer is empty"
        return self._finish_check(answer) if self._finish_check is not None else None

    def _limit(self, run: _Run, system: str) -> str | None:
        budget = run.envelope.budget
        if run.steps >= budget.max_steps:
            return f"used all {budget.max_steps} steps"
        if run.failures >= self._limits.breaker_failures:
            return f"circuit breaker: {run.failures} failures in a row"
        if budget.max_output_tokens is not None and run.output_tokens >= budget.max_output_tokens:
            return f"used its {budget.max_output_tokens} output tokens"
        if run.input_tokens + self._estimate(run, system) > budget.max_input_tokens:
            return f"the next turn wouldn't fit in its {budget.max_input_tokens} input tokens"
        if self._near(budget.deadline):
            return "reached its deadline"
        return None

    def _near(self, deadline: datetime | None) -> bool:
        if deadline is None:
            return False
        return (deadline - self._clock.now()).total_seconds() <= self._limits.deadline_margin_s

    def _estimate(self, run: _Run, system: str) -> int:
        chars = len(system) + sum(len(m.content) for m in run.messages)
        return max(int(chars / self._limits.chars_per_token) + 1, run.last_input)

    async def _turn(self, run: _Run, system: str, *, finishing: bool) -> AgentStep | None:
        run.steps += 1
        request = LlmRequest(
            tier=self.profile.tier,
            purpose=self.profile.purpose,
            system=system,
            messages=tuple(run.messages),
            max_tokens=self.profile.turn_max_tokens,
            response_schema=STEP_SCHEMA,
        )
        try:
            response = await self._llm.complete(request)
        except HarnessError as exc:
            run.failures += 1
            log.warning("agent %s: the model call failed: %s", self.profile.kind, exc)
            return None
        run.input_tokens += response.usage.input_tokens
        run.last_input = response.usage.input_tokens
        run.output_tokens += response.usage.output_tokens
        try:
            step = AgentStep.model_validate_json(response.text)
            if response.stop_reason not in {"end_turn", "stop_sequence"}:
                raise ValueError(f"stopped early: {response.stop_reason}")
            if finishing and step.action != "finish":
                raise ValueError("only finish is allowed now")
        except (ValidationError, ValueError) as exc:
            run.failures += 1
            run.messages += [
                LlmMessage(role="assistant", content=response.text or "(empty)"),
                LlmMessage(
                    role="user",
                    content=f"That wasn't a usable action ({exc}). Answer with one JSON action.",
                ),
            ]
            return None
        run.messages.append(LlmMessage(role="assistant", content=response.text))
        return step

    async def _call(self, run: _Run, ctx: TaskContext, step: AgentStep) -> None:
        tool = step.tool or ""
        allowed = {t.name for t in self.tools_for(run.envelope)}
        try:
            arguments = json.loads(step.arguments_json or "{}")
            if not isinstance(arguments, dict):
                raise ValueError("arguments must be a JSON object")
        except ValueError as exc:
            run.failures += 1
            self._observe(run, tool, f"Your arguments aren't a JSON object ({exc}).")
            return
        if tool not in allowed:
            run.failures += 1
            self._observe(
                run, tool, f"{tool!r} isn't one of your tools: {', '.join(sorted(allowed))}."
            )
            return
        signature = f"{tool}:{json.dumps(arguments, sort_keys=True)}"
        run.calls[signature] = run.calls.get(signature, 0) + 1
        if run.calls[signature] > self._limits.repeat_limit:
            run.stopped = f"circuit breaker: called {tool} with the same arguments again"
            return
        result = await ctx.call(tool, arguments)
        run.tools_called.append(
            {"tool": tool, "decision": result.decision.value, "reason": result.reason.value}
        )
        if result.reason in FATAL:
            run.stopped = f"its token can't be used any more ({result.reason.value})"
            return
        if result.reason is Reason.BUDGET_EXHAUSTED:
            run.stopped = "used its tool budget"
            return
        if result.decision is Decision.ALLOWED:
            run.failures = 0
            self._observe(run, tool, json.dumps(result.output, ensure_ascii=False, default=str))
        elif result.decision is Decision.HELD:
            run.failures = 0
            self._observe(run, tool, f"Held for a person's approval ({result.approval_id}).")
        else:
            run.failures += 1
            detail = "; ".join(result.errors) or result.message
            self._observe(run, tool, f"{result.decision.value}: {result.reason.value}. {detail}")

    def _observe(self, run: _Run, source: str, text: str) -> None:
        cut = self._limits.observation_chars
        shown = text if len(text) <= cut else text[:cut] + " …(cut)"
        run.observations.append(f"{source}: {shown}")
        run.messages.append(LlmMessage(role="user", content=f"Result of {source}: {shown}"))

    def _read_board(self, envelope: TaskEnvelope) -> str:
        tasks = self._board.tasks(for_=envelope.principal)
        rows = [
            {"task_id": str(t.task_id), "kind": t.kind, "status": getattr(t, "status", "")}
            for t in tasks
        ]
        return json.dumps(rows, default=str)

    # -------------------------------------------------------------- stopping early

    async def _partial(self, run: _Run, system: str, ctx: TaskContext) -> TaskResult:
        why = run.stopped or "stopped"
        await ctx.note(f"Stopped: {why}.", kind="stopped")
        budget = run.envelope.budget
        reserve = self._limits.final_reserve_tokens
        room = budget.max_input_tokens - run.input_tokens
        wrap_up = (
            not why.startswith("its token")
            and not why.startswith("circuit breaker")
            and not why.startswith("reached its deadline")
            and room >= max(reserve, self._estimate(run, system))
        )
        if wrap_up:
            run.messages.append(
                LlmMessage(
                    role="user",
                    content=f"You must stop now ({why}). Finish with the best answer you can "
                    "give from what you found, and say what is left unchecked.",
                )
            )
            step = await self._turn(run, system, finishing=True)
            if step is not None and step.answer and self._check(step.answer) is None:
                return self._result(run, step.answer, partial=True)
        found = "\n".join(f"- {o[:300]}" for o in run.observations[-5:]) or "- nothing yet"
        answer = f"Stopped before finishing ({why}). What was found so far:\n{found}"
        return self._result(run, answer, partial=True)

    def _result(self, run: _Run, answer: str, *, partial: bool) -> TaskResult:
        return TaskResult(
            output={
                "answer": answer,
                "stopped": run.stopped,
                "steps": run.steps,
                "input_tokens": run.input_tokens,
                "output_tokens": run.output_tokens,
                "tools_called": list(run.tools_called),
            },
            summary=answer[:500],
            partial=partial,
        )
