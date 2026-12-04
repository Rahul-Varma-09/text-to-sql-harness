"""The task board (P6.9): every task, as it stands now, projected from the task streams and
kept current by live notifications. The orchestrator, agents (P9) and Laya work from it; the
Task monitor (P6.10) shows it.

**A projection, nothing more.** Each ``BoardTask`` is a pure fold of its ``task:<id>``
stream (``project_task``, ``apply_task``); the board can be dropped and rebuilt from the
events at any time, and is, on start. ``rebuild`` reads the newest ORCH_BOARD_SIZE tasks
from ``tasks:index``.

**Live.** ``start`` listens for changes to task streams (``EventNotifier``: LISTEN/NOTIFY on
Postgres, so tasks run by any process show up), *then* rebuilds, so nothing between the two
is missed; each change reads the task's events after the ones the board has. A change is
idempotent: reading twice applies nothing twice. ``subscribe`` hands each updated task to a
watcher (the Task monitor's live stream).

**Scoped views.** ``tasks(for_=principal)`` shows a person or an agent only the tasks they
run, the tasks run for them, and everything those started (children, grandchildren); an
admin sees all. Agents read the board this way (P9).
"""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Iterable, Sequence
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from pydantic import AwareDatetime, Field, JsonValue, NonNegativeInt, PositiveInt

from harness.core import (
    TASK_INDEX_STREAM,
    TASK_STREAM_PREFIX,
    CoreModel,
    Event,
    EventNotifier,
    EventStore,
    NotFoundError,
    Principal,
    Role,
    TaskStatus,
)

log = logging.getLogger(__name__)

RETRY_S = 1.0
"""How long the follower waits before listening again after losing the notifications."""
_FINAL_STEPS = {"succeeded", "failed", "cancelled"}


class BoardStep(CoreModel):
    at: AwareDatetime
    tool: str
    decision: str
    reason: str


class BoardNote(CoreModel):
    at: AwareDatetime
    kind: str
    """``plan``, ``progress``, ``finding``... as the task posted it."""
    text: str
    data: dict[str, JsonValue] = Field(default_factory=dict)


class BoardTask(CoreModel):
    task_id: UUID
    kind: str
    runs_as: str
    """``agent:<id>`` or ``user:<id>``: whose rights it uses."""
    runs_as_id: str
    on_behalf_of: str | None = None
    """The user an agent's task acts for."""
    parent_task_id: UUID | None = None
    depth: NonNegativeInt = 0
    status: TaskStatus
    submitted_at: AwareDatetime
    started_at: AwareDatetime | None = None
    finished_at: AwareDatetime | None = None
    max_steps: PositiveInt
    steps: tuple[BoardStep, ...] = ()
    notes: tuple[BoardNote, ...] = ()
    summary: str = ""
    error: str | None = None
    cancelled_by: str | None = None
    last_seq: int
    """The last event folded in: what to read after."""

    @property
    def done(self) -> bool:
        return self.status in (TaskStatus.SUCCEEDED, TaskStatus.FAILED, TaskStatus.CANCELLED)


def apply_task(task: BoardTask | None, event: Event) -> BoardTask | None:
    """The task after ``event``. Unknown event types are skipped (later phases add theirs);
    a stream must start with ``task.submitted``."""
    step = event.type.removeprefix("task.")
    payload = event.payload
    if task is None:
        if step != "submitted":
            return None
        envelope: dict[str, Any] = payload["envelope"]  # type: ignore[assignment]
        principal = envelope["principal"]
        return BoardTask(
            task_id=envelope["task_id"],
            kind=envelope["kind"],
            runs_as=f"{principal['kind']}:{principal['subject_id']}",
            runs_as_id=principal["subject_id"],
            on_behalf_of=principal.get("on_behalf_of"),
            parent_task_id=envelope.get("parent_task_id"),
            depth=envelope.get("delegation_depth", 0),
            status=TaskStatus.QUEUED,
            submitted_at=event.occurred_at,
            max_steps=envelope["budget"]["max_steps"],
            last_seq=event.seq,
        )
    changes: dict[str, Any] = {"last_seq": event.seq}
    if step == "started":
        changes |= {"status": TaskStatus.RUNNING, "started_at": event.occurred_at}
    elif step == "tool_called":
        call = BoardStep(
            at=event.occurred_at,
            tool=str(payload["tool"]),
            decision=str(payload["decision"]),
            reason=str(payload["reason"]),
        )
        changes["steps"] = (*task.steps, call)
    elif step == "noted":
        note = BoardNote.model_validate({"at": event.occurred_at, **payload})
        changes["notes"] = (*task.notes, note)
    elif step in _FINAL_STEPS:
        changes |= {"status": TaskStatus(step), "finished_at": event.occurred_at}
        result = payload.get("result")
        if isinstance(result, dict):
            changes["summary"] = str(result.get("summary", ""))
        if "error" in payload:
            changes["error"] = payload["error"]
        if "cancelled_by" in payload:
            changes["cancelled_by"] = payload["cancelled_by"]
    return task.model_copy(update=changes)


def project_task(events: Iterable[Event], task: BoardTask | None = None) -> BoardTask | None:
    """Fold ``events`` (in order) onto ``task``."""
    for event in events:
        if task is not None and event.seq <= task.last_seq:
            continue  # already folded in
        task = apply_task(task, event)
    return task


class TaskBoard:
    def __init__(self, events: EventStore, notifier: EventNotifier, *, size: PositiveInt) -> None:
        self._events = events
        self._notifier = notifier
        self._size = size
        self._tasks: dict[UUID, BoardTask] = {}
        self._watchers: list[asyncio.Queue[BoardTask]] = []
        self._follower: asyncio.Task[None] | None = None
        self._ready = asyncio.Event()

    # ------------------------------------------------------------------ building

    async def rebuild(self) -> None:
        """Forget everything and fold the newest ORCH_BOARD_SIZE tasks from their events."""
        listed = await self._events.read(TASK_INDEX_STREAM)
        ids = list(dict.fromkeys(UUID(str(e.payload["task_id"])) for e in listed))
        self._tasks = {}
        for task_id in ids[-self._size :]:
            await self.refresh(task_id)

    async def refresh(self, task_id: UUID) -> BoardTask | None:
        """Fold in the task's events the board hasn't seen; tell watchers if it changed."""
        known = self._tasks.get(task_id)
        start = 0 if known is None else known.last_seq + 1
        events = await self._events.read(f"{TASK_STREAM_PREFIX}{task_id}", from_seq=start)
        if not events:
            return known
        task = project_task(events, known)
        if task is None:
            return None
        self._tasks[task_id] = task
        self._trim()
        for queue in self._watchers:
            queue.put_nowait(task)
        return task

    def _trim(self) -> None:
        """Keep the newest ``size`` tasks, dropping finished ones first."""
        excess = len(self._tasks) - self._size
        if excess <= 0:
            return
        by_age = sorted(self._tasks.values(), key=lambda t: (not t.done, t.submitted_at))
        for task in by_age[:excess]:
            del self._tasks[task.task_id]

    # ------------------------------------------------------------------ following

    async def start(self) -> None:
        """Follow the task streams in the background; returns once the board is built."""
        if self._follower is None:
            self._follower = asyncio.create_task(self._follow(), name="task-board")
        await self._ready.wait()

    async def stop(self) -> None:
        if self._follower is not None:
            self._follower.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._follower
            self._follower = None
            self._ready.clear()

    async def _follow(self) -> None:
        while True:
            try:
                async with self._notifier.listen(TASK_STREAM_PREFIX) as changes:
                    await self.rebuild()  # after listening starts: nothing falls between
                    self._ready.set()
                    async for change in changes:
                        await self.refresh(UUID(change.stream_id.removeprefix(TASK_STREAM_PREFIX)))
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("the task board lost its notifications; listening again")
                await asyncio.sleep(RETRY_S)

    @asynccontextmanager
    async def subscribe(self) -> AsyncIterator[AsyncIterator[BoardTask]]:
        """Each task as it changes, from now until the context exits."""
        queue: asyncio.Queue[BoardTask] = asyncio.Queue()
        self._watchers.append(queue)

        async def updates() -> AsyncIterator[BoardTask]:
            while True:
                yield await queue.get()

        try:
            yield updates()
        finally:
            self._watchers.remove(queue)

    # ------------------------------------------------------------------ reading

    def tasks(
        self, *, for_: Principal | None = None, status: TaskStatus | None = None
    ) -> list[BoardTask]:
        """Newest first; with ``for_``, only what that principal may see."""
        visible = self._visible(for_) if for_ is not None else set(self._tasks)
        found = [
            t
            for t in self._tasks.values()
            if t.task_id in visible and (status is None or t.status is status)
        ]
        return sorted(found, key=lambda t: t.submitted_at, reverse=True)

    def get(self, task_id: UUID, *, for_: Principal | None = None) -> BoardTask:
        task = self._tasks.get(task_id)
        if task is None or (for_ is not None and task_id not in self._visible(for_)):
            raise NotFoundError(f"no task {task_id} on the board")  # unseen looks the same
        return task

    def children(self, task_id: UUID) -> Sequence[BoardTask]:
        return sorted(
            (t for t in self._tasks.values() if t.parent_task_id == task_id),
            key=lambda t: t.submitted_at,
        )

    def _visible(self, principal: Principal) -> set[UUID]:
        if Role.ADMIN in principal.roles:
            return set(self._tasks)
        me = principal.subject_id
        visible = {t.task_id for t in self._tasks.values() if me in (t.runs_as_id, t.on_behalf_of)}
        grew = True
        while grew:  # and everything those tasks started
            more = {
                t.task_id
                for t in self._tasks.values()
                if t.parent_task_id in visible and t.task_id not in visible
            }
            visible |= more
            grew = bool(more)
        return visible
