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
from typing import Any, Protocol
from uuid import UUID

from harness.core import (
    TASK_FINAL,
    Budget,
    Clock,
    NotFoundError,
    Principal,
    PrincipalKind,
    TaskEnvelope,
    TaskRun,
    TaskStatus,
)
from harness.query import InvestigationUpdate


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
    return Principal(
        subject_id=f"agent-{kind.removeprefix('agent.')}",
        kind=PrincipalKind.AGENT,
        display_name=display_name,
        roles=person.roles,
        domains=person.domains,
        db_role=person.db_role,
        on_behalf_of=person.subject_id,
    )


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
        yield InvestigationUpdate(kind="started", task_id=str(task_id))
        seen = 0
        while True:
            run = await self._orchestrator.wait(task_id, self._poll_s)
            for note in self._notes(task_id, principal)[seen:]:
                seen += 1
                if note.kind == "plan":
                    yield InvestigationUpdate(kind="note", task_id=str(task_id), text=note.text)
            if run.status in TASK_FINAL:
                break
        yield self._finished(run)

    def _notes(self, task_id: UUID, principal: Principal) -> Sequence[Any]:
        try:
            return tuple(self._board.get(task_id, for_=principal).notes)
        except NotFoundError:
            return ()  # the board hasn't seen it yet, or isn't running here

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
        return InvestigationUpdate(
            kind="finished",
            task_id=task_id,
            text=answer if isinstance(answer, str) else result.summary,
            partial=result.partial,
            stopped=stopped if isinstance(stopped, str) else None,
            steps=steps if isinstance(steps, int) else run.steps,
            tools=tuple(
                str(t["tool"])
                for t in (tools if isinstance(tools, list) else [])
                if isinstance(t, dict) and "tool" in t
            ),
            skill=self._skill(),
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
