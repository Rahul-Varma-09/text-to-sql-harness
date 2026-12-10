"""T1: the app's worker runs a background-lane task the API queued (P10.9), with the
container's handlers and event store, and leaves a finished task alone when it comes back."""

import asyncio
from uuid import UUID

from pydantic import SecretStr

from app.container import build_container
from app.jobs import build_worker
from harness.config import Settings
from harness.core import FakeClock, TaskStatus
from harness.jobs import TASK_RUN
from harness.observability import Telemetry
from harness.orchestration import QueuedOrchestrator
from testkit.contracts.orchestrator import CONTRACT_HANDLERS, TOKEN, WHEN, envelope


class HeldQueue:
    def __init__(self) -> None:
        self.held: list[tuple[UUID, SecretStr]] = []

    async def enqueue(self, task_id: UUID, token: SecretStr) -> None:
        self.held.append((task_id, token))


def test_the_worker_runs_a_queued_task(settings: Settings, telemetry: Telemetry) -> None:
    clock = FakeClock(WHEN)
    container = build_container(settings, telemetry=telemetry, clock=clock)
    container.__dict__["task_handlers"] = dict(CONTRACT_HANDLERS)  # before anything reads them
    queue = HeldQueue()
    api = QueuedOrchestrator(
        queue, container.stores.events, clock, kinds=CONTRACT_HANDLERS, poll_s=0.01
    )
    task = envelope()
    asyncio.run(api.submit(task, TOKEN))
    ((task_id, token),) = queue.held

    worker = build_worker(settings, containers=lambda: container, eager=True)
    message = (str(task_id), token.get_secret_value())
    assert worker.tasks[TASK_RUN].delay(*message).get() == "ran (attempt 1)"
    done = asyncio.run(api.get(task.task_id))
    assert done.status is TaskStatus.SUCCEEDED
    assert done.result is not None
    assert done.result.output == dict(task.inputs)
    # the broker delivers the same message again: nothing runs twice
    assert worker.tasks[TASK_RUN].delay(*message).get() == "already succeeded"
