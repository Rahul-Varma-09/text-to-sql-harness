"""T3: jobs travel through the real Redis broker and result backend from .env.integration:
the API's producer queues by name, a worker consuming the routed queue runs it, and the
result comes back. Needs `make infra-up`."""

import asyncio
import threading
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from celery.contrib.testing.worker import start_worker
from pydantic import SecretStr

from adapter_cache_redis import redis_cache
from harness.config import Settings, load_settings
from harness.core import EventDraft, FakeClock, IngestRun, InMemoryEventStore, TaskStatus
from harness.jobs import (
    AGENTS_QUEUE,
    BEAT_INSIGHTS_SWEEP,
    INGEST_QUEUE,
    INSIGHTS_QUEUE,
    INSIGHTS_SWEEP,
    CeleryJobs,
    CeleryTaskQueue,
    ScheduleLock,
    create_producer,
    create_worker,
)
from harness.knowledge import RunSummary
from harness.orchestration import QueuedOrchestrator, QueuedTaskRunner
from testkit.contracts.orchestrator import CONTRACT_HANDLERS, TOKEN, WHEN, RecordingTools, envelope

pytestmark = pytest.mark.redis

SETTINGS = load_settings(Path(__file__).resolve().parents[3] / ".env.integration", environ={})


async def test_a_queued_ingest_job_runs_on_a_worker_and_reports_back() -> None:
    ran: list[tuple[str, bool]] = []

    async def runner(source_id: str, force: bool) -> RunSummary:
        ran.append((source_id, force))
        return RunSummary(
            run=IngestRun(run_id="run-it", source_id=source_id, started_at=datetime.now(UTC)),
            new=(),
            changed=(),
            unchanged=0,
            removed=(),
            processed=(),
        )

    async def sources() -> Sequence[str]:
        return ["dw_ch"]

    worker_app = create_worker(SETTINGS, runner=runner, sources=sources)
    producer = create_producer(SETTINGS)
    with start_worker(
        worker_app,
        pool="solo",
        queues=[INGEST_QUEUE],
        perform_ping_check=False,
        shutdown_timeout=10,
    ):
        ticket = await CeleryJobs(producer).submit_ingest("dw_ch", force=True)
        assert ticket.state == "queued"
        result = producer.AsyncResult(ticket.job_id).get(timeout=20)
    assert ran == [("dw_ch", True)]
    assert result["run"]["run_id"] == "run-it"


async def _no_ingest(source_id: str, force: bool) -> RunSummary:
    raise AssertionError("not part of this test")


async def _no_sources() -> Sequence[str]:
    return []


def _fresh(settings: Settings, **sections: Any) -> Settings:
    """Its own cache prefix, so keys from earlier runs can't decide this one."""
    cache = settings.cache.model_copy(update={"key_prefix": f"t2s:it:{uuid4().hex}:"})
    return settings.model_copy(update={"cache": cache, **sections})


def _purge(settings: Settings) -> None:
    """Drop messages earlier runs left on the queues."""
    create_producer(settings).control.purge()


def test_two_workers_on_redis_fire_a_schedule_once() -> None:
    """P10.9: two Beat replicas each send the sweep; two workers take one message each; the
    claim in the shared Redis cache lets only the first run it."""
    settings = _fresh(
        SETTINGS,
        insights=SETTINGS.insights.model_copy(update={"schedule_cron": "30 3 * * *"}),
    )
    _purge(settings)
    ran: list[str] = []

    async def claim(name: str, slot: datetime, owner: str) -> bool:
        cache = redis_cache(settings)  # one per task: each runs on its own event loop
        try:
            return await ScheduleLock(cache, ttl_s=60).claim(name, slot, owner)
        finally:
            await cache.close()

    def replica(name: str) -> Any:
        async def sweep() -> dict[str, Any]:
            ran.append(name)
            return {"ran_on": name}

        return create_worker(
            settings, runner=_no_ingest, sources=_no_sources, sweep=sweep, claim=claim
        )

    producer = create_producer(settings)
    results = []
    # one Celery worker per process: the replicas take turns, sharing only Redis
    for name in ("a", "b"):
        with start_worker(
            replica(name),
            pool="solo",
            queues=[INSIGHTS_QUEUE],
            perform_ping_check=False,
            shutdown_timeout=10,
        ):
            beat = {"scheduled": BEAT_INSIGHTS_SWEEP}  # each Beat replica's message
            sent = producer.send_task(INSIGHTS_SWEEP, kwargs=beat, queue=INSIGHTS_QUEUE)
            results.append(sent.get(timeout=20))
    assert ran == ["a"]
    assert results == [
        {"ran_on": "a"},
        {"skipped": "this scheduled run already ran elsewhere"},
    ]


def test_a_task_cut_off_mid_run_is_run_again_by_a_worker_on_redis() -> None:
    """P10.9: the API queues a background task on the real broker; the worker that first
    took it died after starting it (its ``task.started`` is all it left); the broker's
    message reaches a worker that came back, which runs it again from the start."""
    settings = _fresh(SETTINGS)
    _purge(settings)
    events = InMemoryEventStore()
    clock = FakeClock(WHEN)
    api = QueuedOrchestrator(
        CeleryTaskQueue(create_producer(settings)),
        events,
        clock,
        kinds=CONTRACT_HANDLERS,
        poll_s=0.05,
    )
    task = envelope()
    stream = f"task:{task.task_id}"

    async def submit_and_die() -> None:
        await api.submit(task, TOKEN)
        # what the cut-off worker managed to record before it went away
        started = EventDraft(
            type="task.started", actor_id="orchestrator", occurred_at=clock.now(), payload={}
        )
        await events.append(stream, [started])

    asyncio.run(submit_and_die())
    finished = threading.Event()
    said: list[str] = []
    runner = QueuedTaskRunner(
        events, clock, RecordingTools(), CONTRACT_HANDLERS, max_attempts=3, poll_s=0.05
    )

    async def run_task(task_id: str, token: str) -> str:
        said.append(await runner.run(UUID(task_id), SecretStr(token)))
        finished.set()
        return said[-1]

    worker = create_worker(settings, runner=_no_ingest, sources=_no_sources, run_task=run_task)
    with start_worker(
        worker, pool="solo", queues=[AGENTS_QUEUE], perform_ping_check=False, shutdown_timeout=10
    ):
        assert finished.wait(20), "no worker ran the queued task"
    assert said == ["ran (attempt 2)"]
    done = asyncio.run(api.get(task.task_id))
    assert done.status is TaskStatus.SUCCEEDED
    types = [e.type for e in asyncio.run(events.read(stream))]
    assert types == [
        "task.submitted",
        "task.started",
        "task.retried",
        "task.started",
        "task.succeeded",
    ]
