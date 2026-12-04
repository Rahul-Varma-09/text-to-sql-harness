"""Orchestrator port (P6.7): runs a ``TaskEnvelope`` somewhere (in this process, Hermes in
dev, Scion in production) and reports how it went.

A task runs with a capability token: every tool it calls goes through the gateway with that
token, whatever runs it. The governed wrapper (``harness.orchestration``) is what hands an
adapter the task's own token; an adapter never mints one.
"""

from enum import StrEnum
from typing import Protocol, runtime_checkable
from uuid import UUID

from pydantic import AwareDatetime, Field, JsonValue, NonNegativeInt, PositiveFloat, SecretStr

from harness.core._base import CoreModel
from harness.core.principal import Principal
from harness.core.task import TaskEnvelope

TASK_STREAM_PREFIX = "task:"
"""Each task's events: ``task:<task_id>`` (submitted, started, tool_called, noted, then
succeeded, failed or cancelled). Every adapter writes them; the task board reads them."""
TASK_INDEX_STREAM = "tasks:index"
"""One ``task.listed`` event (``task_id``) per task, oldest first."""

ORCHESTRATORS_ENTRY_POINT_GROUP = "t2s.orchestrators"
"""Entry-point group of orchestrator factories: ``in_process`` built in, ``hermes`` (P6.8)."""


class TaskStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


TASK_FINAL = frozenset({TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED})


class TaskToken(CoreModel):
    """The capability token a task runs with, as the governed wrapper hands it over."""

    token: SecretStr
    """Never logged or stored; an adapter passes it to the gateway (or to its agent)."""
    token_id: str


class TaskResult(CoreModel):
    output: dict[str, JsonValue] = Field(default_factory=dict)
    summary: str = ""
    partial: bool = False
    """It stopped early (a budget ran out) and this is what it had."""


class TaskRun(CoreModel):
    envelope: TaskEnvelope
    status: TaskStatus
    token_id: str
    """The capability token it runs with (never the token itself)."""
    submitted_at: AwareDatetime
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None
    steps: NonNegativeInt = 0
    """Tool calls made so far."""
    result: TaskResult | None = None
    error: str | None = None
    cancelled_by: str | None = None

    @property
    def task_id(self) -> UUID:
        return self.envelope.task_id

    @property
    def done(self) -> bool:
        return self.status in TASK_FINAL


@runtime_checkable
class Orchestrator(Protocol):
    def kinds(self) -> frozenset[str]:
        """The task kinds it can run (``agent.analyst``, ``insights.sweep``...)."""
        ...

    async def submit(self, envelope: TaskEnvelope, token: TaskToken) -> TaskRun:
        """Start ``envelope``, its tool calls made with ``token``. ``ValueError`` for a kind
        it can't run, ``ConflictError`` for a task id already used. Returns at once (queued
        or running)."""
        ...

    async def get(self, task_id: UUID) -> TaskRun:
        """The task's state; ``NotFoundError`` for an unknown task."""
        ...

    async def wait(self, task_id: UUID, timeout_s: PositiveFloat) -> TaskRun:
        """The task's state once it finishes, or after ``timeout_s`` (whichever is first)."""
        ...

    async def cancel(self, task_id: UUID, by: Principal) -> TaskRun:
        """Stop the task; ``ConflictError`` if it already finished. Who may cancel is the
        governed wrapper's decision, not the adapter's."""
        ...
