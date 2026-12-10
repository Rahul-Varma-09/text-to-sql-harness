"""T1: the worker orchestrator (P10.9). The API only records and queues; a worker runs the
task; a task cut off by a worker's restart is run again when the queue hands it back, up to
ORCH_WORKER_MAX_ATTEMPTS; a task delivered twice, or cancelled, isn't run again."""

from collections.abc import Mapping
from uuid import UUID

import pytest
from pydantic import SecretStr

from harness.core import (
    FakeClock,
    InMemoryEventStore,
    TaskEnvelope,
    TaskResult,
    TaskStatus,
)
from harness.orchestration import (
    QueuedOrchestrator,
    QueuedTaskRunner,
    TaskContext,
    TaskHandler,
)
from testkit.contracts.orchestrator import (
    ASHA,
    CONTRACT_HANDLERS,
    TOKEN,
    WHEN,
    RecordingTools,
    envelope,
)

KIND = "contract.restartable"


class HeldQueue:
    """Keeps what the API queues, as a broker does until a worker takes it."""

    def __init__(self, *, broken: bool = False) -> None:
        self.held: list[tuple[UUID, SecretStr]] = []
        self._broken = broken

    async def enqueue(self, task_id: UUID, token: SecretStr) -> None:
        if self._broken:
            raise ConnectionError("broker down")
        self.held.append((task_id, token))


class WorkerDied(BaseException):
    """A worker killed mid-task: nothing after it is recorded, as with a real restart."""


class Restartable:
    """A task that calls a tool, then dies on its first ``deaths`` runs."""

    def __init__(self, deaths: int) -> None:
        self.runs = 0
        self._deaths = deaths

    async def __call__(self, envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
        self.runs += 1
        await ctx.call("query.ask", {"question": "revenue"})
        if self.runs <= self._deaths:
            raise WorkerDied
        return TaskResult(output={"runs": self.runs}, summary="done")


@pytest.fixture
def events() -> InMemoryEventStore:
    return InMemoryEventStore()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(WHEN)


@pytest.fixture
def tools() -> RecordingTools:
    return RecordingTools()


def api(events: InMemoryEventStore, clock: FakeClock, queue: HeldQueue) -> QueuedOrchestrator:
    return QueuedOrchestrator(queue, events, clock, kinds={*CONTRACT_HANDLERS, KIND}, poll_s=0.01)


def worker(
    events: InMemoryEventStore,
    clock: FakeClock,
    tools: RecordingTools,
    handlers: Mapping[str, TaskHandler],
    max_attempts: int = 3,
) -> QueuedTaskRunner:
    return QueuedTaskRunner(events, clock, tools, handlers, max_attempts=max_attempts, poll_s=0.01)


async def deliver(runner: QueuedTaskRunner, queue: HeldQueue, task_id: UUID) -> str:
    """The broker hands the task to ``runner``; a worker that dies leaves it queued."""
    token = dict(queue.held)[task_id]
    try:
        return await runner.run(task_id, token)
    except WorkerDied:
        return "died"


async def types(events: InMemoryEventStore, task_id: UUID) -> list[str]:
    return [e.type for e in await events.read(f"task:{task_id}")]


async def test_the_api_records_and_queues_but_runs_nothing(
    events: InMemoryEventStore, clock: FakeClock
) -> None:
    queue = HeldQueue()
    task = envelope()
    run = await api(events, clock, queue).submit(task, TOKEN)
    assert run.status is TaskStatus.QUEUED
    assert queue.held == [(task.task_id, TOKEN.token)]
    assert await types(events, task.task_id) == ["task.submitted"]
    assert TOKEN.token.get_secret_value() not in run.model_dump_json()


async def test_a_worker_runs_the_queued_task_and_the_api_reads_it(
    events: InMemoryEventStore, clock: FakeClock, tools: RecordingTools
) -> None:
    queue = HeldQueue()
    orchestrator = api(events, clock, queue)
    task = envelope()
    await orchestrator.submit(task, TOKEN)
    said = await deliver(worker(events, clock, tools, CONTRACT_HANDLERS), queue, task.task_id)
    assert said == "ran (attempt 1)"
    done = await orchestrator.wait(task.task_id, 1)
    assert done.status is TaskStatus.SUCCEEDED
    assert done.result == TaskResult(output=dict(task.inputs), summary="echoed")


async def test_a_task_cut_off_by_a_restart_is_run_again(
    events: InMemoryEventStore, clock: FakeClock, tools: RecordingTools
) -> None:
    queue = HeldQueue()
    orchestrator = api(events, clock, queue)
    task = envelope(KIND)
    await orchestrator.submit(task, TOKEN)
    handler = Restartable(deaths=1)
    first = worker(events, clock, tools, {KIND: handler})
    assert await deliver(first, queue, task.task_id) == "died"
    cut_off = await orchestrator.get(task.task_id)
    assert cut_off.status is TaskStatus.RUNNING  # nothing recorded its end

    # the broker hands the unacknowledged task to a worker that came back
    second = worker(events, clock, tools, {KIND: handler})
    assert await deliver(second, queue, task.task_id) == "ran (attempt 2)"
    done = await orchestrator.wait(task.task_id, 1)
    assert done.status is TaskStatus.SUCCEEDED
    assert done.result == TaskResult(output={"runs": 2}, summary="done")
    assert handler.runs == 2
    assert await types(events, task.task_id) == [
        "task.submitted",
        "task.started",
        "task.tool_called",
        "task.retried",
        "task.started",
        "task.tool_called",
        "task.succeeded",
    ]
    retried = [e for e in await events.read(f"task:{task.task_id}") if e.type == "task.retried"]
    assert retried[0].payload == {"attempt": 2}
    # each run called its tool with the task's own token
    assert [c[0] for c in tools.calls] == [TOKEN.token.get_secret_value()] * 2


async def test_a_task_cut_off_too_often_fails_saying_so(
    events: InMemoryEventStore, clock: FakeClock, tools: RecordingTools
) -> None:
    queue = HeldQueue()
    orchestrator = api(events, clock, queue)
    task = envelope(KIND)
    await orchestrator.submit(task, TOKEN)
    handler = Restartable(deaths=5)
    runner = worker(events, clock, tools, {KIND: handler}, max_attempts=2)
    assert [await deliver(runner, queue, task.task_id) for _ in range(3)] == [
        "died",
        "died",
        "gave up",
    ]
    failed = await orchestrator.get(task.task_id)
    assert failed.status is TaskStatus.FAILED
    assert failed.error == "the task was cut off 2 times and isn't tried again"
    assert handler.runs == 2


async def test_a_task_delivered_again_after_it_finished_is_left_alone(
    events: InMemoryEventStore, clock: FakeClock, tools: RecordingTools
) -> None:
    queue = HeldQueue()
    task = envelope(KIND)
    await api(events, clock, queue).submit(task, TOKEN)
    handler = Restartable(deaths=0)
    runner = worker(events, clock, tools, {KIND: handler})
    assert await deliver(runner, queue, task.task_id) == "ran (attempt 1)"
    assert await deliver(runner, queue, task.task_id) == "already succeeded"
    assert handler.runs == 1


async def test_a_task_cancelled_while_queued_never_starts(
    events: InMemoryEventStore, clock: FakeClock, tools: RecordingTools
) -> None:
    queue = HeldQueue()
    orchestrator = api(events, clock, queue)
    task = envelope(KIND)
    await orchestrator.submit(task, TOKEN)
    cancelled = await orchestrator.cancel(task.task_id, ASHA)
    assert (cancelled.status, cancelled.cancelled_by) == (TaskStatus.CANCELLED, "user:u-asha")
    handler = Restartable(deaths=0)
    assert await deliver(worker(events, clock, tools, {KIND: handler}), queue, task.task_id) == (
        "already cancelled"
    )
    assert handler.runs == 0


async def test_a_cancel_asked_of_a_gone_worker_is_kept_when_the_task_comes_back(
    events: InMemoryEventStore, clock: FakeClock, tools: RecordingTools
) -> None:
    queue = HeldQueue()
    orchestrator = api(events, clock, queue)
    task = envelope(KIND)
    await orchestrator.submit(task, TOKEN)
    handler = Restartable(deaths=1)
    assert await deliver(worker(events, clock, tools, {KIND: handler}), queue, task.task_id) == (
        "died"
    )
    asked = await orchestrator.cancel(task.task_id, ASHA)
    assert asked.status is TaskStatus.RUNNING  # no worker is there to stop it yet
    again = worker(events, clock, tools, {KIND: handler})
    assert await deliver(again, queue, task.task_id) == "cancelled"
    done = await orchestrator.get(task.task_id)
    assert (done.status, done.cancelled_by) == (TaskStatus.CANCELLED, "user:u-asha")
    assert handler.runs == 1


async def test_a_task_the_broker_refuses_fails(
    events: InMemoryEventStore, clock: FakeClock
) -> None:
    run = await api(events, clock, HeldQueue(broken=True)).submit(envelope(), TOKEN)
    assert (run.status, run.error) == (
        TaskStatus.FAILED,
        "the task could not be queued for a worker",
    )


async def test_a_kind_the_worker_lacks_fails_the_task(
    events: InMemoryEventStore, clock: FakeClock, tools: RecordingTools
) -> None:
    queue = HeldQueue()
    task = envelope(KIND)
    await api(events, clock, queue).submit(task, TOKEN)
    assert await deliver(worker(events, clock, tools, {}), queue, task.task_id) == "unknown kind"
    failed = await api(events, clock, queue).get(task.task_id)
    assert failed.error == f"no task kind {KIND!r} in this worker"


async def test_the_api_refuses_kinds_it_doesnt_queue(
    events: InMemoryEventStore, clock: FakeClock
) -> None:
    with pytest.raises(ValueError, match=r"no task kind 'other\.kind' here"):
        await api(events, clock, HeldQueue()).submit(envelope("other.kind"), TOKEN)
