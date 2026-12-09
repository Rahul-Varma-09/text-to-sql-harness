"""The in-process orchestrator (P6.7): runs tasks as asyncio tasks in this process.

The default for both lanes (ORCH_INTERACTIVE, ORCH_BACKGROUND) until Hermes (dev, P6.8) or
Scion (production, P10). A task kind is a registered ``TaskHandler``; it gets a
``TaskContext`` whose ``call`` is the only way to a tool: through the gateway, with the
task's token, counted against the envelope's step budget.

Every step is an event on the task's stream (``task:<id>``): submitted, started, each tool
call and note, then succeeded, failed or cancelled; each task is also listed on
``tasks:index``. The state anyone reads is folded from those
events, so it outlives the run and the task board (P6.9) projects the same stream. At most
ORCH_MAX_CONCURRENT tasks run at once; the rest wait as queued. A task still unfinished in
the events but not running here was cut off by a restart: cancelling it records that.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from pydantic import JsonValue, PositiveInt, SecretStr

from harness.core import (
    NEW_STREAM,
    TASK_INDEX_STREAM,
    TASK_STREAM_PREFIX,
    Clock,
    ConcurrencyConflictError,
    ConflictError,
    Event,
    EventDraft,
    EventStore,
    HarnessError,
    NotFoundError,
    Principal,
    TaskEnvelope,
    TaskResult,
    TaskRun,
    TaskStatus,
    TaskToken,
    set_usage_scope,
)
from harness.governance import GatewayResult

log = logging.getLogger(__name__)

STREAM_PREFIX = TASK_STREAM_PREFIX
INDEX_STREAM = TASK_INDEX_STREAM
ORCHESTRATOR_ACTOR = "orchestrator"


class ToolCaller(Protocol):
    """The gateway, as a task sees it."""

    async def call(self, token: str, tool: str, arguments: Mapping[str, Any]) -> GatewayResult: ...


class StepBudgetExceededError(HarnessError):
    """The task asked for more tool calls than its budget's ``max_steps``."""


Append = Callable[[str, dict[str, JsonValue]], Awaitable[None]]
"""Records one of the task's events (``tool_called``, ``noted``) on its stream."""


class TaskContext:
    """What a running task may do: call tools (governed, counted) and post notes to the
    task board, nothing else."""

    def __init__(
        self, envelope: TaskEnvelope, token: SecretStr, tools: ToolCaller, append: Append
    ) -> None:
        self.envelope = envelope
        self._token = token
        self._tools = tools
        self._append = append
        self.steps = 0

    @property
    def token(self) -> SecretStr:
        """The task's own token: what a child task is started with (P9.6)."""
        return self._token

    @property
    def steps_left(self) -> int:
        return self.envelope.budget.max_steps - self.steps

    async def call(self, tool: str, arguments: Mapping[str, Any]) -> GatewayResult:
        """Call ``tool`` through the gateway with the task's token. A refusal comes back as
        a result (the task decides what to do about it); running out of steps raises."""
        if self.steps_left <= 0:
            raise StepBudgetExceededError(
                f"the task used all {self.envelope.budget.max_steps} of its steps"
            )
        self.steps += 1
        result = await self._tools.call(self._token.get_secret_value(), tool, arguments)
        await self._append(
            "tool_called",
            {
                "tool": result.tool,
                "call_id": result.call_id,
                "decision": result.decision.value,
                "reason": result.reason.value,
            },
        )
        return result

    async def note(
        self, text: str, *, kind: str = "progress", data: Mapping[str, JsonValue] | None = None
    ) -> None:
        """Tell whoever watches the task board what the task is doing: a plan step, progress,
        something found. Not a step: notes cost nothing."""
        if not text.strip():
            raise ValueError("a note needs text")
        await self._append("noted", {"kind": kind, "text": text, "data": dict(data or {})})


TaskHandler = Callable[[TaskEnvelope, TaskContext], Awaitable[TaskResult]]


def _fold(events: Sequence[Event]) -> TaskRun:
    first = events[0]
    state: dict[str, Any] = {
        "envelope": first.payload["envelope"],
        "token_id": first.payload["token_id"],
        "status": TaskStatus.QUEUED,
        "submitted_at": first.occurred_at,
        "steps": 0,
    }
    for event in events[1:]:
        step = event.type.removeprefix("task.")
        if step == "started":
            state |= {"status": TaskStatus.RUNNING, "started_at": event.occurred_at}
        elif step == "tool_called":
            state["steps"] += 1
        elif step not in ("succeeded", "failed", "cancelled"):
            continue  # notes and anything later phases add: the board's, not the run's
        else:
            state |= {"status": TaskStatus(step), "finished_at": event.occurred_at}
            state |= {k: v for k, v in event.payload.items() if k != "steps"}
    return TaskRun.model_validate(state)


class InProcessOrchestrator:
    def __init__(
        self,
        tools: ToolCaller,
        events: EventStore,
        clock: Clock,
        *,
        max_concurrent: PositiveInt,
        handlers: Mapping[str, TaskHandler] | None = None,
    ) -> None:
        self._tools = tools
        self._events = events
        self._clock = clock
        self._slots = asyncio.Semaphore(max_concurrent)
        self._handlers: dict[str, TaskHandler] = {}
        self._running: dict[UUID, asyncio.Task[None]] = {}
        self._cancelled_by: dict[UUID, str] = {}
        for kind, handler in (handlers or {}).items():
            self.register(kind, handler)

    def register(self, kind: str, handler: TaskHandler) -> None:
        if kind in self._handlers:
            raise ValueError(f"task kind {kind!r} is already registered")
        self._handlers[kind] = handler

    def kinds(self) -> frozenset[str]:
        return frozenset(self._handlers)

    async def submit(self, envelope: TaskEnvelope, token: TaskToken) -> TaskRun:
        handler = self._handlers.get(envelope.kind)
        if handler is None:
            raise ValueError(f"no task kind {envelope.kind!r} here")
        submitted = self._draft(
            "submitted",
            envelope.principal.subject_id,
            {"envelope": envelope.model_dump(mode="json"), "token_id": token.token_id},
        )
        try:
            await self._events.append(self._stream(envelope.task_id), [submitted], NEW_STREAM)
        except ConcurrencyConflictError as exc:
            raise ConflictError(f"task {envelope.task_id} already exists") from exc
        listed: dict[str, JsonValue] = {"task_id": str(envelope.task_id)}
        await self._events.append(INDEX_STREAM, [self._draft("listed", ORCHESTRATOR_ACTOR, listed)])
        self._running[envelope.task_id] = asyncio.create_task(
            self._run(envelope, token.token, handler), name=f"task-{envelope.task_id}"
        )
        return await self.get(envelope.task_id)

    async def get(self, task_id: UUID) -> TaskRun:
        events = await self._events.read(self._stream(task_id))
        if not events:
            raise NotFoundError(f"no task {task_id}")
        return _fold(events)

    async def wait(self, task_id: UUID, timeout_s: float) -> TaskRun:
        running = self._running.get(task_id)
        if running is not None:
            await asyncio.wait({running}, timeout=timeout_s)
        return await self.get(task_id)

    async def cancel(self, task_id: UUID, by: Principal) -> TaskRun:
        run = await self.get(task_id)
        if run.done:
            raise ConflictError(f"task {task_id} already {run.status}")
        actor = f"{by.kind.value}:{by.subject_id}"
        running = self._running.get(task_id)
        if running is None:  # cut off by a restart: nothing to stop, only to record
            await self._finish(task_id, "cancelled", by.subject_id, {"cancelled_by": actor})
        else:
            self._cancelled_by[task_id] = actor
            running.cancel()
            await asyncio.wait({running})
        return await self.get(task_id)

    # ------------------------------------------------------------------ running

    async def _run(self, envelope: TaskEnvelope, token: SecretStr, handler: TaskHandler) -> None:
        task_id = envelope.task_id

        async def append(step: str, payload: dict[str, JsonValue]) -> None:
            await self._append(task_id, step, ORCHESTRATOR_ACTOR, payload)

        context = TaskContext(envelope, token, self._tools, append)
        who = envelope.principal
        # this task's LLM calls are spent for its user on its kind's lane (P10.5); the task
        # runs in its own asyncio task, so the scope stays with it
        set_usage_scope(user=who.on_behalf_of or who.subject_id, lane=envelope.kind)
        try:
            async with self._slots:
                await self._append(task_id, "started", ORCHESTRATOR_ACTOR, {})
                async with asyncio.timeout(self._seconds_left(envelope.budget.deadline)):
                    result = await handler(envelope, context)
            await self._finish(
                task_id, "succeeded", ORCHESTRATOR_ACTOR, {"result": result.model_dump(mode="json")}
            )
        except asyncio.CancelledError:
            actor = self._cancelled_by.pop(task_id, "orchestrator:shutdown")
            await self._finish(task_id, "cancelled", ORCHESTRATOR_ACTOR, {"cancelled_by": actor})
        except TimeoutError:
            await self._fail(task_id, "the task ran past its deadline")
        except HarnessError as exc:  # the harness's own errors are safe to show
            await self._fail(task_id, str(exc))
        except Exception:
            log.exception("task %s (%s) failed", task_id, envelope.kind)
            await self._fail(
                task_id, f"the {envelope.kind!r} task failed; the details are in the log"
            )
        finally:
            self._running.pop(task_id, None)

    def _seconds_left(self, deadline: datetime | None) -> float | None:
        if deadline is None:
            return None
        return max(0.0, (deadline - self._clock.now()).total_seconds())

    async def _fail(self, task_id: UUID, error: str) -> None:
        await self._finish(task_id, "failed", ORCHESTRATOR_ACTOR, {"error": error})

    async def _finish(
        self, task_id: UUID, step: str, actor_id: str, payload: dict[str, JsonValue]
    ) -> None:
        await self._append(task_id, step, actor_id, payload)

    async def _append(
        self, task_id: UUID, step: str, actor_id: str, payload: dict[str, JsonValue]
    ) -> None:
        await self._events.append(self._stream(task_id), [self._draft(step, actor_id, payload)])

    def _draft(self, step: str, actor_id: str, payload: dict[str, JsonValue]) -> EventDraft:
        return EventDraft(
            type=f"task.{step}", actor_id=actor_id, occurred_at=self._clock.now(), payload=payload
        )

    @staticmethod
    def _stream(task_id: UUID) -> str:
        return f"{STREAM_PREFIX}{task_id}"
