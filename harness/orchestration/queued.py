"""The worker orchestrator (P10.9): the background lane's tasks run in a worker process.

``ORCH_BACKGROUND=worker``. The API side, ``QueuedOrchestrator``, records a task as the
in-process adapter does (``task.submitted`` on its stream, a line on the task index) and puts
it on a queue (``TaskQueue``: Celery's ``agents`` queue); it never runs a task. ``get`` and
``wait`` read the shared event store, so the API only submits and reads.

The worker side, ``QueuedTaskRunner``, takes a task off the queue and runs it with the same
handlers and the same recording as the in-process adapter (``run_task``). A task can reach it
more than once: the queue hands a task cut off by a worker's restart (or a lost acknowledgement)
to another worker. So the runner reads the stream first:

- a task already finished is left alone (``already succeeded``...);
- a task started before and never finished was cut off: it is run again from the start,
  recorded as ``task.retried`` with the attempt number, up to ``ORCH_WORKER_MAX_ATTEMPTS``
  attempts in all; past that it fails, saying so;
- a task cancelled while queued is never started.

Every background kind is safe to run again: the agents read through governed tools, and what
they change goes through approvals or proposals a person decides, so a rerun can at most ask
again. Cancelling a running task records ``task.cancel_requested``; the worker watching the
stream stops it (and the governed wrapper has already revoked its token, so its next tool
call is refused anyway).

The task's own token travels in the queue message, as the API holds it in memory for the
in-process adapter: it is never written to the event store, is narrowed to the task's scopes
and expires with its deadline. The broker must be as private as the API's own network."""

import asyncio
import logging
from collections.abc import Collection, Mapping, Sequence
from typing import Final, Protocol
from uuid import UUID

from pydantic import JsonValue, PositiveFloat, PositiveInt, SecretStr

from harness.core import (
    Clock,
    ConflictError,
    Event,
    EventStore,
    NotFoundError,
    Principal,
    TaskEnvelope,
    TaskRun,
    TaskToken,
)
from harness.orchestration.in_process import (
    ORCHESTRATOR_ACTOR,
    TaskHandler,
    ToolCaller,
    fold_task,
    read_task,
    record_submitted,
    run_task,
    task_draft,
    task_stream,
)

log = logging.getLogger(__name__)

WORKER: Final = "worker"
"""The adapter's name in ORCH_BACKGROUND / ORCH_INTERACTIVE."""
CANCEL_REQUESTED: Final = "task.cancel_requested"
STARTED: Final = "task.started"
CANCEL_POLLS: Final = 10
"""How many worker polls (ORCH_WORKER_POLL_MS) ``cancel`` waits for the worker to stop a
running task; a worker that has gone records it when the task is delivered again."""


class TaskQueue(Protocol):
    """Where the API puts a recorded task for a worker (Celery in ``harness.jobs``)."""

    async def enqueue(self, task_id: UUID, token: SecretStr) -> None: ...


class QueuedOrchestrator:
    """The API side: records, queues, reads; runs nothing."""

    def __init__(
        self,
        queue: TaskQueue,
        events: EventStore,
        clock: Clock,
        *,
        kinds: Collection[str],
        poll_s: PositiveFloat,
    ) -> None:
        self._queue = queue
        self._events = events
        self._clock = clock
        self._kinds = frozenset(kinds)
        self._poll_s = poll_s

    def kinds(self) -> frozenset[str]:
        return self._kinds

    async def submit(self, envelope: TaskEnvelope, token: TaskToken) -> TaskRun:
        if envelope.kind not in self._kinds:
            raise ValueError(f"no task kind {envelope.kind!r} here")
        await record_submitted(self._events, self._clock, envelope, token)
        try:
            await self._queue.enqueue(envelope.task_id, token.token)
        except Exception:
            log.exception("task %s could not be queued", envelope.task_id)
            await self._append(
                envelope.task_id, "failed", {"error": "the task could not be queued for a worker"}
            )
        return await self.get(envelope.task_id)

    async def get(self, task_id: UUID) -> TaskRun:
        return await read_task(self._events, task_id)

    async def wait(self, task_id: UUID, timeout_s: float) -> TaskRun:
        """The task once it is done, or as it is after ``timeout_s``: read every
        ``ORCH_WORKER_POLL_MS`` (the worker writes to the same event store)."""
        loop = asyncio.get_running_loop()
        until = loop.time() + max(0.0, timeout_s)
        while True:
            run = await self.get(task_id)
            left = until - loop.time()
            if run.done or left <= 0:
                return run
            await asyncio.sleep(min(self._poll_s, left))

    async def cancel(self, task_id: UUID, by: Principal) -> TaskRun:
        events = await self._events.read(task_stream(task_id))
        if not events:
            raise NotFoundError(f"no task {task_id}")
        run = fold_task(events)
        if run.done:
            raise ConflictError(f"task {task_id} already {run.status}")
        actor = f"{by.kind.value}:{by.subject_id}"
        if not any(e.type == STARTED for e in events):  # still queued: it never starts
            await self._append(task_id, "cancelled", {"cancelled_by": actor}, by.subject_id)
        else:  # running in a worker, which watches for this and records the cancellation
            await self._append(task_id, "cancel_requested", {"cancelled_by": actor}, by.subject_id)
            return await self.wait(task_id, self._poll_s * CANCEL_POLLS)
        return await self.get(task_id)

    async def _append(
        self,
        task_id: UUID,
        step: str,
        payload: dict[str, JsonValue],
        actor_id: str = ORCHESTRATOR_ACTOR,
    ) -> None:
        await self._events.append(
            task_stream(task_id), [task_draft(self._clock, step, actor_id, payload)]
        )


class QueuedTaskRunner:
    """The worker side: runs a queued task once more, if it should run at all."""

    def __init__(
        self,
        events: EventStore,
        clock: Clock,
        tools: ToolCaller,
        handlers: Mapping[str, TaskHandler],
        *,
        max_attempts: PositiveInt,
        poll_s: PositiveFloat,
    ) -> None:
        self._events = events
        self._clock = clock
        self._tools = tools
        self._handlers = dict(handlers)
        self._max_attempts = max_attempts
        self._poll_s = poll_s

    async def run(self, task_id: UUID, token: SecretStr) -> str:
        """Run the task and say what happened: ``ran (attempt n)``, or why it didn't run."""
        events = await self._events.read(task_stream(task_id))
        if not events:
            log.warning("queued task %s has no events; nothing to run", task_id)
            return "unknown task"
        run = fold_task(events)
        if run.done:
            return f"already {run.status.value}"
        if any(e.type == CANCEL_REQUESTED for e in events):
            await self._append(task_id, "cancelled", {"cancelled_by": self._canceller(events)})
            return "cancelled"
        attempts = sum(e.type == STARTED for e in events)
        if attempts >= self._max_attempts:
            await self._append(
                task_id,
                "failed",
                {"error": f"the task was cut off {attempts} times and isn't tried again"},
            )
            return "gave up"
        envelope = run.envelope
        handler = self._handlers.get(envelope.kind)
        if handler is None:
            await self._append(
                task_id, "failed", {"error": f"no task kind {envelope.kind!r} in this worker"}
            )
            return "unknown kind"
        if attempts:
            await self._append(task_id, "retried", {"attempt": attempts + 1})
            log.info("task %s cut off before; attempt %s", task_id, attempts + 1)
        await self._run_watched(envelope, token, handler)
        return f"ran (attempt {attempts + 1})"

    async def _run_watched(
        self, envelope: TaskEnvelope, token: SecretStr, handler: TaskHandler
    ) -> None:
        cancelled_by: list[str] = []
        running = asyncio.create_task(
            run_task(
                self._events,
                self._clock,
                self._tools,
                envelope,
                token,
                handler,
                cancelled_by=lambda: cancelled_by[0] if cancelled_by else "orchestrator:shutdown",
            ),
            name=f"task-{envelope.task_id}",
        )
        while not running.done():
            done, _ = await asyncio.wait({running}, timeout=self._poll_s)
            if done:
                break
            events = await self._events.read(task_stream(envelope.task_id))
            if any(e.type == CANCEL_REQUESTED for e in events):
                cancelled_by.append(self._canceller(events))
                running.cancel()
                await asyncio.wait({running})
        await running

    @staticmethod
    def _canceller(events: Sequence[Event]) -> str:
        for event in reversed(events):
            if event.type == CANCEL_REQUESTED:
                return str(event.payload.get("cancelled_by", ORCHESTRATOR_ACTOR))
        return ORCHESTRATOR_ACTOR

    async def _append(self, task_id: UUID, step: str, payload: dict[str, JsonValue]) -> None:
        await self._events.append(
            task_stream(task_id), [task_draft(self._clock, step, ORCHESTRATOR_ACTOR, payload)]
        )
