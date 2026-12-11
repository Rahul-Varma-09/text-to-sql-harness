"""Tasks cut off mid-run (a restart, a lost process) end as failed, not running for ever.

A task's events end with ``succeeded``, ``failed`` or ``cancelled``, written by whatever ran
it. When that process stops mid-task, nothing writes the end, and the task stays "running"
on the board. No run outlasts its budget's deadline (the runner stops it there, in any
lane), so once a task is ORCH_OVERDUE_GRACE_S past its deadline with no end recorded,
nothing is running it: ``OverdueTasks`` records ``failed`` saying so.

At start it checks the unfinished tasks on the board: the overdue ones are closed at once,
the rest are checked again when their deadline (plus the grace) passes. Safe with several
API replicas and with workers, since it never touches a task whose deadline is still ahead;
appends are made against the last event read, so a real end written meanwhile wins.
A task with no deadline is left alone (an admin can cancel it).
"""

import asyncio
import contextlib
import logging
from collections.abc import Iterable
from datetime import timedelta
from uuid import UUID

from harness.core import Clock, ConcurrencyConflictError, EventStore

from .in_process import ORCHESTRATOR_ACTOR, fold_task, task_draft, task_stream

log = logging.getLogger(__name__)

OVERDUE_ERROR = "cut off: the process running it stopped before it finished"


class OverdueTasks:
    def __init__(self, events: EventStore, clock: Clock, *, grace_s: float) -> None:
        self._events = events
        self._clock = clock
        self._grace = timedelta(seconds=grace_s)
        self._waiting: dict[UUID, asyncio.Task[None]] = {}

    async def close(self, task_id: UUID) -> bool | None:
        """Close the task if it is overdue: True when it was closed; False when it ended or
        isn't due yet; None when it has no deadline."""
        while True:
            found = await self._events.read(task_stream(task_id))
            if not found:
                return False
            run = fold_task(found)
            deadline = run.envelope.budget.deadline
            if run.done:
                return False
            if deadline is None:
                return None
            if self._clock.now() < deadline + self._grace:
                return False
            draft = task_draft(self._clock, "failed", ORCHESTRATOR_ACTOR, {"error": OVERDUE_ERROR})
            try:
                await self._events.append(task_stream(task_id), [draft], found[-1].seq)
            except ConcurrencyConflictError:
                continue  # something was written meanwhile: look again
            kind = run.envelope.kind
            log.warning("task %s (%s) was cut off mid-run; recorded it as failed", task_id, kind)
            return True

    async def start(self, unfinished: Iterable[UUID]) -> list[UUID]:
        """Close what is overdue now; watch the rest until their deadline. Returns the ids
        closed now."""
        closed = []
        for task_id in unfinished:
            outcome = await self.close(task_id)
            if outcome:
                closed.append(task_id)
            elif outcome is False:
                await self._watch(task_id)
        return closed

    async def _watch(self, task_id: UUID) -> None:
        found = await self._events.read(task_stream(task_id))
        if not found or fold_task(found).done:
            return
        deadline = fold_task(found).envelope.budget.deadline
        if deadline is None:
            return
        wait = max(0.0, (deadline + self._grace - self._clock.now()).total_seconds())

        async def later() -> None:
            await asyncio.sleep(wait)
            try:
                await self.close(task_id)
            except Exception:
                log.exception("could not check task %s for being cut off", task_id)
            finally:
                self._waiting.pop(task_id, None)

        self._waiting[task_id] = asyncio.create_task(later(), name=f"overdue-{task_id}")

    async def stop(self) -> None:
        for waiting in list(self._waiting.values()):
            waiting.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await waiting
        self._waiting.clear()
