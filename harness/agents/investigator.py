"""Handing a question to an agent (P9.4): the L3 lane's ``Investigator``.

The question becomes an agent task: the agent runs as itself (an agent principal) **on behalf
of** the person who asked, with their roles and database role, through the governed
orchestrator. The person's own capability token is issued for the agent's scopes and tool
budget, and the orchestrator delegates it to the task, so every tool call is the person's
rights, narrowed, and revoking theirs stops the agent. While the task runs, its plan notes
from the task board come back as they are posted; then the answer, partial when it was
stopped early.
"""

from collections.abc import AsyncIterator, Callable, Sequence
from datetime import timedelta
from typing import Any, Final, Protocol
from uuid import UUID

from harness.core import (
    TASK_FINAL,
    Budget,
    Clock,
    NotFoundError,
    Principal,
    TaskEnvelope,
    TaskRun,
    TaskStatus,
)
from harness.orchestration import acting_for
from harness.query import InvestigationUpdate

OK_DECISIONS: Final = frozenset({"allowed", "held"})
"""Tool calls that went through (or wait for a person); the rest were refused or failed."""


class Submitter(Protocol):
    """The governed orchestrator, as an investigator uses it."""

    async def submit(self, envelope: TaskEnvelope, token: str) -> TaskRun: ...

    async def wait(self, task_id: UUID, timeout_s: float) -> TaskRun: ...


class Issuer(Protocol):
    async def issue(
        self, principal: Principal, scopes: frozenset[str], *, budget_units: int, by: Principal
    ) -> Any: ...


class NoteReader(Protocol):
    def get(self, task_id: UUID, *, for_: Principal | None = None) -> Any: ...


def agent_principal(kind: str, display_name: str, person: Principal) -> Principal:
    """The agent of ``kind`` acting for ``person``: their roles, domains and database role."""
    return acting_for(kind, display_name, person)


class AgentInvestigator:
    def __init__(
        self,
        kind: str,
        display_name: str,
        orchestrator: Submitter,
        tokens: Issuer,
        board: NoteReader,
        clock: Clock,
        *,
        scopes: Sequence[str],
        budget: Callable[[], Budget],
        tool_units: int,
        poll_s: float,
        skill: Callable[[], str],
    ) -> None:
        """``budget`` builds each task's budget (its deadline from now); ``skill`` names the
        skill version the agent works with, for the answer's record."""
        self.kind = kind
        self._name = display_name
        self._orchestrator = orchestrator
        self._tokens = tokens
        self._board = board
        self._clock = clock
        self._scopes = frozenset(scopes)
        self._budget = budget
        self._units = tool_units
        self._poll_s = poll_s
        self._skill = skill

    async def investigate(
        self, question: str, principal: Principal, session_id: str
    ) -> AsyncIterator[InvestigationUpdate]:
        issued = await self._tokens.issue(
            principal, self._scopes, budget_units=self._units, by=principal
        )
        envelope = TaskEnvelope(
            kind=self.kind,
            principal=agent_principal(self.kind, self._name, principal),
            inputs={"task": question, "session_id": session_id},
            scopes=self._scopes,
            budget=self._budget(),
            created_at=self._clock.now(),
        )
        run = await self._orchestrator.submit(envelope, issued.token)
        task_id = run.envelope.task_id
        yield InvestigationUpdate(
            kind="started", task_id=str(task_id), max_steps=envelope.budget.max_steps
        )
        seen_notes = seen_steps = 0
        while True:
            run = await self._orchestrator.wait(task_id, self._poll_s)
            notes, steps = self._trace(task_id, principal)
            fresh = [(n.at, 0, i, self._note(task_id, n)) for i, n in enumerate(notes[seen_notes:])]
            fresh += [
                (s.at, 1, i, self._step(task_id, s)) for i, s in enumerate(steps[seen_steps:])
            ]
            seen_notes, seen_steps = len(notes), len(steps)
            for *_, update in sorted(fresh, key=lambda f: f[:3]):
                yield update
            if run.status in TASK_FINAL:
                break
        yield self._finished(run)

    def _trace(self, task_id: UUID, principal: Principal) -> tuple[Sequence[Any], Sequence[Any]]:
        """The task's notes and tool calls on the board, as far as they go now."""
        try:
            task = self._board.get(task_id, for_=principal)
        except NotFoundError:
            return (), ()  # the board hasn't seen it yet, or isn't running here
        return tuple(task.notes), tuple(task.steps)

    @staticmethod
    def _note(task_id: UUID, note: Any) -> InvestigationUpdate:
        return InvestigationUpdate(
            kind="note", task_id=str(task_id), text=note.text, note_kind=note.kind
        )

    @staticmethod
    def _step(task_id: UUID, step: Any) -> InvestigationUpdate:
        return InvestigationUpdate(
            kind="tool", task_id=str(task_id), text=step.tool, decision=step.decision
        )

    def _finished(self, run: TaskRun) -> InvestigationUpdate:
        task_id = str(run.envelope.task_id)
        result = run.result
        if run.status is not TaskStatus.SUCCEEDED or result is None:
            why = run.error or f"the task {run.status.value}"
            return InvestigationUpdate(kind="failed", task_id=task_id, text=why)
        out = result.output
        answer = out.get("answer")
        tools = out.get("tools_called")
        stopped = out.get("stopped")
        steps = out.get("steps")
        tokens_in, tokens_out = out.get("input_tokens"), out.get("output_tokens")
        called = [t for t in (tools if isinstance(tools, list) else []) if isinstance(t, dict)]
        called = [t for t in called if "tool" in t]
        return InvestigationUpdate(
            kind="finished",
            task_id=task_id,
            text=answer if isinstance(answer, str) else result.summary,
            partial=result.partial,
            stopped=stopped if isinstance(stopped, str) else None,
            steps=steps if isinstance(steps, int) else run.steps,
            tools=tuple(str(t["tool"]) for t in called),
            failed_tools=tuple(
                str(t["tool"]) for t in called if t.get("decision") not in OK_DECISIONS
            ),
            skill=self._skill(),
            input_tokens=tokens_in if isinstance(tokens_in, int) else 0,
            output_tokens=tokens_out if isinstance(tokens_out, int) else 0,
        )


def deadline_budget(
    clock: Clock,
    *,
    max_steps: int,
    max_input_tokens: int,
    max_output_tokens: int,
    tool_units: int,
    deadline_s: float,
) -> Callable[[], Budget]:
    """A budget factory: the same limits, a deadline ``deadline_s`` from when it's called."""

    def build() -> Budget:
        return Budget(
            max_steps=max_steps,
            max_input_tokens=max_input_tokens,
            max_output_tokens=max_output_tokens,
            max_tool_units=tool_units,
            deadline=clock.now() + timedelta(seconds=deadline_s),
        )

    return build
