"""T2: the worker orchestrator (P10.9) passes the Orchestrator contract: the API side records
and queues, a worker side takes each task off the queue and runs it, and the two share
nothing but the event store (as the API and a Celery worker share Postgres)."""

import asyncio
from typing import Any
from uuid import UUID

import pytest
from pydantic import SecretStr

from harness.core import Clock, EventStore, FakeClock, InMemoryEventStore, Orchestrator
from harness.orchestration import QueuedOrchestrator, QueuedTaskRunner
from testkit.contracts import OrchestratorContract
from testkit.contracts.orchestrator import CONTRACT_HANDLERS, WHEN, RecordingTools


class LocalQueue:
    """A queue whose worker is an asyncio task in this process."""

    def __init__(self, worker: QueuedTaskRunner) -> None:
        self._worker = worker
        self.running: set[asyncio.Task[str]] = set()

    async def enqueue(self, task_id: UUID, token: SecretStr) -> None:
        job = asyncio.create_task(self._worker.run(task_id, token))
        self.running.add(job)
        job.add_done_callback(self.running.discard)


def worker_pair(
    tools: RecordingTools, events: EventStore, clock: Clock
) -> tuple[QueuedOrchestrator, LocalQueue]:
    runner = QueuedTaskRunner(events, clock, tools, CONTRACT_HANDLERS, max_attempts=3, poll_s=0.01)
    queue = LocalQueue(runner)
    api = QueuedOrchestrator(queue, events, clock, kinds=CONTRACT_HANDLERS, poll_s=0.01)
    return api, queue


class TestWorkerOrchestrator(OrchestratorContract):
    @pytest.fixture
    def tools(self) -> RecordingTools:
        return RecordingTools()

    @pytest.fixture
    def orchestrator(self, tools: RecordingTools) -> Orchestrator:
        api, _ = worker_pair(tools, InMemoryEventStore(), FakeClock(WHEN))
        return api

    @pytest.fixture
    def tool_calls(self, tools: RecordingTools) -> list[tuple[str, str, dict[str, Any]]]:
        return tools.calls
