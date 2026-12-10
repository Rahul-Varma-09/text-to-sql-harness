"""T1: tasks cut off mid-run (their process stopped) end as failed once past their deadline,
so the board doesn't show them running for ever; a task still within its deadline, one that
ended, and one with no deadline are left alone."""

import asyncio
from datetime import timedelta
from uuid import UUID

import pytest
from pydantic import JsonValue

from harness.core import Budget, FakeClock, InMemoryEventStore, TaskStatus
from harness.orchestration import OVERDUE_ERROR, OverdueTasks
from harness.orchestration.in_process import (
    ORCHESTRATOR_ACTOR,
    read_task,
    record_submitted,
    task_draft,
    task_stream,
)
from testkit.contracts.orchestrator import TOKEN, WHEN, envelope

GRACE_S = 0.05


@pytest.fixture
def events() -> InMemoryEventStore:
    return InMemoryEventStore()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(WHEN)


async def _cut_off(
    events: InMemoryEventStore, clock: FakeClock, *, deadline_s: float | None
) -> UUID:
    """A task that started and made a step, then its process stopped."""
    deadline = None if deadline_s is None else WHEN + timedelta(seconds=deadline_s)
    task = envelope(budget=Budget(max_steps=4, max_input_tokens=1000, deadline=deadline))
    await record_submitted(events, clock, task, TOKEN)
    note: dict[str, JsonValue] = {"kind": "plan", "text": "look", "data": {}}
    steps: tuple[tuple[str, dict[str, JsonValue]], ...] = (("started", {}), ("noted", note))
    for step, payload in steps:
        await events.append(
            task_stream(task.task_id), [task_draft(clock, step, ORCHESTRATOR_ACTOR, payload)]
        )
    return task.task_id


async def test_a_task_past_its_deadline_is_recorded_as_failed(
    events: InMemoryEventStore, clock: FakeClock
) -> None:
    task_id = await _cut_off(events, clock, deadline_s=60)
    clock.advance(timedelta(hours=55))
    overdue = OverdueTasks(events, clock, grace_s=GRACE_S)
    assert await overdue.start([task_id]) == [task_id]
    run = await read_task(events, task_id)
    assert (run.status, run.error) == (TaskStatus.FAILED, OVERDUE_ERROR)
    assert await overdue.start([task_id]) == []  # once


async def test_tasks_still_within_their_deadline_are_closed_only_when_it_passes(
    events: InMemoryEventStore, clock: FakeClock
) -> None:
    task_id = await _cut_off(events, clock, deadline_s=GRACE_S)
    overdue = OverdueTasks(events, clock, grace_s=GRACE_S)
    assert await overdue.start([task_id]) == []
    assert (await read_task(events, task_id)).status == TaskStatus.RUNNING
    clock.advance(timedelta(seconds=1))
    await asyncio.sleep(4 * GRACE_S)
    assert (await read_task(events, task_id)).status == TaskStatus.FAILED
    await overdue.stop()


async def test_a_task_that_ends_meanwhile_keeps_its_own_end(
    events: InMemoryEventStore, clock: FakeClock
) -> None:
    task_id = await _cut_off(events, clock, deadline_s=GRACE_S)
    overdue = OverdueTasks(events, clock, grace_s=GRACE_S)
    await overdue.start([task_id])
    result: dict[str, JsonValue] = {"result": {"output": {}, "summary": "done"}}
    await events.append(
        task_stream(task_id), [task_draft(clock, "succeeded", ORCHESTRATOR_ACTOR, result)]
    )
    clock.advance(timedelta(seconds=1))
    await asyncio.sleep(4 * GRACE_S)
    assert (await read_task(events, task_id)).status == TaskStatus.SUCCEEDED
    await overdue.stop()


async def test_a_task_with_no_deadline_is_left_alone(
    events: InMemoryEventStore, clock: FakeClock
) -> None:
    task_id = await _cut_off(events, clock, deadline_s=None)
    clock.advance(timedelta(days=3))
    overdue = OverdueTasks(events, clock, grace_s=GRACE_S)
    assert await overdue.start([task_id]) == []
    assert (await read_task(events, task_id)).status == TaskStatus.RUNNING
    await overdue.stop()


async def test_stopping_drops_the_watches(events: InMemoryEventStore, clock: FakeClock) -> None:
    task_id = await _cut_off(events, clock, deadline_s=3600)
    overdue = OverdueTasks(events, clock, grace_s=GRACE_S)
    await overdue.start([task_id])
    await overdue.stop()
    assert (await read_task(events, task_id)).status == TaskStatus.RUNNING
