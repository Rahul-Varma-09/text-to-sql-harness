"""The task board (P6.9): rebuilt from events, followed live, scoped per principal."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr

from harness.core import (
    TASK_INDEX_STREAM,
    Budget,
    EventDraft,
    FakeClock,
    InMemoryEventStore,
    NotFoundError,
    Principal,
    PrincipalKind,
    Role,
    StreamChange,
    TaskEnvelope,
    TaskResult,
    TaskStatus,
    TaskToken,
)
from harness.memory import BoardTask, TaskBoard, project_task
from harness.memory import board as board_module
from harness.orchestration import InProcessOrchestrator, TaskContext
from testkit.contracts.orchestrator import RecordingTools

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
SETTLE = 5.0
TOKEN = TaskToken(token=SecretStr("t"), token_id="tok")


def person(subject_id: str, *roles: Role) -> Principal:
    return Principal(
        subject_id=subject_id,
        kind=PrincipalKind.USER,
        display_name=subject_id,
        roles=frozenset(roles or {Role.ANALYST}),
    )


ASHA, RAVI, ROOT = person("u-asha"), person("u-ravi"), person("u-root", Role.ADMIN)
AGENT = Principal(
    subject_id="agent-analyst",
    kind=PrincipalKind.AGENT,
    display_name="Analyst",
    roles=frozenset({Role.ANALYST}),
    on_behalf_of="u-asha",
)


class Rig:
    def __init__(self, size: int = 50) -> None:
        self.clock = FakeClock(NOW, tick=timedelta(seconds=1))
        self.events = InMemoryEventStore()
        self.release = asyncio.Event()
        self.orch = InProcessOrchestrator(
            RecordingTools(),
            self.events,
            self.clock,
            max_concurrent=8,
            handlers={"test.work": self._work, "test.hold": self._hold, "test.fail": self._fail},
        )
        self.board = TaskBoard(self.events, self.events, size=size)

    async def _work(self, envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
        await ctx.note("1. find the drop", kind="plan")
        await ctx.call("query.ask", {"question": "revenue by week"})
        await ctx.note("revenue fell in week 47", kind="finding", data={"week": 47})
        return TaskResult(summary="revenue fell in week 47")

    async def _hold(self, envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
        await self.release.wait()
        return TaskResult()

    async def _fail(self, envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
        raise ValueError("boom")

    async def run(self, kind: str = "test.work", principal: Principal = ASHA, **more: Any) -> UUID:
        envelope = task(kind, principal, **more)
        await self.orch.submit(envelope, TOKEN)
        if kind != "test.hold":
            await self.orch.wait(envelope.task_id, SETTLE)
        return envelope.task_id


def task(kind: str = "test.work", principal: Principal = ASHA, **more: Any) -> TaskEnvelope:
    fields: dict[str, Any] = {
        "kind": kind,
        "principal": principal,
        "scopes": frozenset({"query.*"}),
        "budget": Budget(max_steps=4, max_input_tokens=1000),
        "created_at": NOW,
        **more,
    }
    return TaskEnvelope(**fields)


@pytest.fixture
async def rig() -> AsyncIterator[Rig]:
    rig = Rig()
    yield rig
    rig.release.set()
    await rig.board.stop()


async def _until(check: Any) -> None:
    for _ in range(200):
        if check():
            return
        await asyncio.sleep(0.005)
    raise AssertionError("the board never caught up")


# ------------------------------------------------------------------ the projection


async def test_a_task_is_folded_from_its_events(rig: Rig) -> None:
    task_id = await rig.run()
    t = project_task(await rig.events.read(f"task:{task_id}"))
    assert t is not None
    assert (t.task_id, t.kind, t.runs_as, t.status) == (
        task_id,
        "test.work",
        "user:u-asha",
        TaskStatus.SUCCEEDED,
    )
    assert [(s.tool, s.decision) for s in t.steps] == [("query.ask", "allowed")]
    assert [(n.kind, n.text) for n in t.notes] == [
        ("plan", "1. find the drop"),
        ("finding", "revenue fell in week 47"),
    ]
    assert t.notes[1].data == {"week": 47}
    assert t.summary == "revenue fell in week 47"
    assert t.started_at is not None
    assert t.finished_at is not None
    assert t.submitted_at < t.started_at < t.finished_at


async def test_every_prefix_folds_to_the_orchestrators_view(rig: Rig) -> None:
    task_id = await rig.run()
    events = await rig.events.read(f"task:{task_id}")
    run = await rig.orch.get(task_id)
    board_task = project_task(events)
    assert board_task is not None
    assert (board_task.status, len(board_task.steps)) == (run.status, run.steps)
    for n in range(1, len(events) + 1):  # folding stops nowhere it shouldn't
        partial = project_task(events[:n])
        assert partial is not None
        assert partial.last_seq == n - 1


async def test_folding_is_incremental_and_idempotent(rig: Rig) -> None:
    task_id = await rig.run()
    events = await rig.events.read(f"task:{task_id}")
    whole = project_task(events)
    half = project_task(events[:3])
    assert project_task(events, half) == whole  # the rest folded onto the first half
    assert project_task(events, whole) == whole  # nothing twice


async def test_unknown_events_are_skipped_and_a_headless_stream_is_nothing(rig: Rig) -> None:
    task_id = await rig.run()
    stream = f"task:{task_id}"
    before = project_task(await rig.events.read(stream))
    later = EventDraft(type="task.reviewed", actor_id="laya", occurred_at=NOW, payload={"x": 1})
    await rig.events.append(stream, [later])
    after = project_task(await rig.events.read(stream))
    assert before is not None
    assert after is not None
    assert after.model_copy(update={"last_seq": before.last_seq}) == before
    assert project_task((await rig.events.read(stream))[1:]) is None


async def test_a_failure_shows_its_error(rig: Rig) -> None:
    t = project_task(await rig.events.read(f"task:{await rig.run('test.fail')}"))
    assert t is not None
    assert t.status is TaskStatus.FAILED
    assert t.error is not None
    assert "boom" not in t.error  # the orchestrator's safe message


# ------------------------------------------------------------------ rebuilt and live


async def test_the_board_is_rebuilt_from_events(rig: Rig) -> None:
    ids = [await rig.run() for _ in range(3)] + [await rig.run("test.fail")]
    await rig.board.rebuild()
    assert [t.task_id for t in rig.board.tasks()] == list(reversed(ids))  # newest first
    fresh = TaskBoard(rig.events, rig.events, size=50)
    await fresh.rebuild()
    assert fresh.tasks() == rig.board.tasks()  # the same from the same events


async def test_a_live_board_equals_a_rebuilt_one(rig: Rig) -> None:
    await rig.board.start()
    ids = [await rig.run(), await rig.run("test.fail"), await rig.run("test.hold")]
    await _until(lambda: len(rig.board.tasks()) == 3)
    assert rig.board.get(ids[2]).status is TaskStatus.RUNNING
    rig.release.set()
    await rig.orch.wait(ids[2], SETTLE)
    await _until(lambda: rig.board.get(ids[2]).done)
    rebuilt = TaskBoard(rig.events, rig.events, size=50)
    await rebuilt.rebuild()
    assert rebuilt.tasks() == rig.board.tasks()


async def test_tasks_before_the_start_are_on_the_board(rig: Rig) -> None:
    earlier = await rig.run()
    await rig.board.start()
    assert rig.board.get(earlier).status is TaskStatus.SUCCEEDED


async def test_watchers_see_each_change(rig: Rig) -> None:
    await rig.board.start()
    seen: list[BoardTask] = []
    async with rig.board.subscribe() as updates:
        task_id = await rig.run()

        async def collect() -> None:
            async for update in updates:
                seen.append(update)
                if update.done:
                    return

        await asyncio.wait_for(collect(), SETTLE)
    assert {u.task_id for u in seen} == {task_id}
    assert seen[-1].status is TaskStatus.SUCCEEDED
    assert seen[0].status is TaskStatus.QUEUED


async def test_the_board_keeps_the_newest_and_drops_finished_first() -> None:
    rig = Rig(size=3)
    holding = await rig.run("test.hold")
    done = [await rig.run() for _ in range(3)]
    await rig.board.rebuild()
    assert {t.task_id for t in rig.board.tasks()} == set(done)  # newest three from the index
    await rig.board.refresh(holding)  # a running one comes back into view...
    assert holding in {t.task_id for t in rig.board.tasks()}
    assert done[0] not in {t.task_id for t in rig.board.tasks()}  # ...and the oldest done goes
    rig.release.set()


async def test_the_follower_listens_again_after_losing_notifications(
    rig: Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(board_module, "RETRY_S", 0)
    attempts = 0

    class Flaky:
        @contextlib.asynccontextmanager
        async def listen(self, prefix: str) -> AsyncIterator[AsyncIterator[StreamChange]]:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ConnectionError("database restarted")
            async with rig.events.listen(prefix) as changes:
                yield changes

    board = TaskBoard(rig.events, Flaky(), size=10)
    await asyncio.wait_for(board.start(), SETTLE)
    task_id = await rig.run()
    await _until(lambda: task_id in {t.task_id for t in board.tasks()})
    assert attempts == 2
    await board.stop()


async def test_an_index_entry_without_a_stream_is_skipped(rig: Rig) -> None:
    ghost = uuid4()
    draft = EventDraft(
        type="task.listed", actor_id="x", occurred_at=NOW, payload={"task_id": str(ghost)}
    )
    await rig.events.append(TASK_INDEX_STREAM, [draft])
    real = await rig.run()
    await rig.board.rebuild()
    assert [t.task_id for t in rig.board.tasks()] == [real]


# ------------------------------------------------------------------ scoped views


async def test_each_principal_sees_their_own_tasks_and_what_those_started(rig: Rig) -> None:
    mine = await rig.run(principal=ASHA)
    agents = await rig.run("test.hold", AGENT)  # for Asha
    child = await rig.run(
        "test.work", person("agent-sub"), parent_task_id=agents, delegation_depth=1
    )
    ravis = await rig.run(principal=RAVI)
    await rig.board.rebuild()

    def ids(who: Principal) -> set[UUID]:
        return {t.task_id for t in rig.board.tasks(for_=who)}

    assert ids(ASHA) == {mine, agents, child}
    assert ids(AGENT) == {agents, child}
    assert ids(RAVI) == {ravis}
    assert ids(ROOT) == {mine, agents, child, ravis}
    assert rig.board.get(child, for_=AGENT).parent_task_id == agents
    with pytest.raises(NotFoundError):
        rig.board.get(mine, for_=RAVI)  # unseen looks the same as missing
    assert [t.task_id for t in rig.board.children(agents)] == [child]
    assert [t.task_id for t in rig.board.tasks(status=TaskStatus.RUNNING)] == [agents]
