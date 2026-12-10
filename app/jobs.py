"""Composition for background jobs: the worker's Celery app, with tasks that build the
services they need for each run and release them afterwards."""

from collections.abc import Callable, Sequence
from datetime import datetime
from uuid import UUID

from celery import Celery
from pydantic import JsonValue, SecretStr

from app.caches import build_cache
from app.container import Container, build_container
from harness.config import Settings
from harness.core import reset_usage_scope, set_usage_scope
from harness.jobs import ScheduleLock, create_worker
from harness.knowledge import RunSummary, release
from harness.observability import Telemetry, configure_tracing
from harness.orchestration import QueuedTaskRunner
from harness.semantic import PURPOSE as DRAFTING_LANE

ContainerFactory = Callable[[], Container]
SCHEDULE_CLAIM_SPANS = 4
"""A schedule's claim is kept this many task time limits (CELERY_TASK_TIME_LIMIT_S): long
enough to outlast every redelivery of the run. Each slot has its own key, so the next slot
is never blocked by this one."""


def build_worker(
    settings: Settings,
    *,
    containers: ContainerFactory | None = None,
    eager: bool = False,
) -> Celery:
    """``containers`` builds the services for one task (default: a fresh container from
    settings, sharing one tracer provider per worker process)."""
    telemetry: Telemetry | None = None

    def fresh() -> Container:
        nonlocal telemetry
        telemetry = telemetry or configure_tracing(settings.observability, settings.app)
        return build_container(settings, telemetry=telemetry)

    make = containers or fresh

    async def run(source_id: str, force: bool) -> RunSummary:
        container = make()
        await container.stores.open()
        try:
            summary = await container.ingestion.run(source_id, force=force)
            # the catalog changed: cards, value index and the Cube model follow it
            await container.semantic_changed()
            return summary
        finally:
            await container.close_stores()
            await release(container.vectors)

    async def sources() -> Sequence[str]:
        container = make()
        await container.stores.open()
        try:
            views = await container.sources.list()
        finally:
            await container.close_stores()
        return [v.source_id for v in views if v.registered and v.configured]

    async def recalibrate(source_id: str) -> object:
        container = make()
        await container.stores.open()
        try:
            return await container.calibration.record(source_id)
        finally:
            await container.close_stores()

    async def sweep() -> dict[str, JsonValue]:
        container = make()
        await container.stores.open()
        try:
            report = await container.sweep.run(container.semantic.model)
            return report.model_dump(mode="json")
        finally:
            await container.close_stores()
            await container.source_pool.close()

    async def forecast() -> dict[str, JsonValue]:
        container = make()
        await container.stores.open()
        try:
            runs = await container.forecast_service.run()
            return {
                "published": [
                    {
                        "spec_id": r.spec.id,
                        "status": r.published.status,
                        "series": len(r.published.nodes),
                        "flagged": len(r.published.flagged),
                    }
                    for r in runs
                ]
            }
        finally:
            await container.close_stores()
            await container.source_pool.close()

    async def task(task_id: str, token: str) -> str:
        """Run a background-lane task the API queued (P10.9), with this worker's handlers."""
        container = make()
        await container.stores.open()
        try:
            orch = settings.orchestration
            runner = QueuedTaskRunner(
                container.stores.events,
                container.clock,
                container.gateway,
                container.task_handlers,
                max_attempts=orch.worker_max_attempts,
                poll_s=orch.worker_poll_ms / 1000,
            )
            return await runner.run(UUID(task_id), SecretStr(token))
        finally:
            await container.close_stores()
            await container.source_pool.close()
            await release(container.vectors)

    async def draft() -> dict[str, JsonValue]:
        """Metric drafts from every registered, configured source's query log (P2.6)."""
        container = make()
        await container.stores.open()
        scope = set_usage_scope(lane=DRAFTING_LANE)
        try:
            views = await container.sources.list()
            runs: dict[str, JsonValue] = {}
            for view in views:
                if view.registered and view.configured:
                    adapter = container.source_pool.get(view.source_id)
                    run = await container.metric_drafts.run(view.source_id, adapter)
                    runs[view.source_id] = run.model_dump(mode="json")
            return runs
        finally:
            reset_usage_scope(scope)
            await container.close_stores()
            await container.source_pool.close()

    async def claim(name: str, slot: datetime, owner: str) -> bool:
        """Each scheduled run once across Beat and worker replicas, in the shared cache. A
        cache per claim: each task runs on its own event loop, and a Redis client is bound to
        the loop it was made on."""
        cache = build_cache(settings)
        try:
            lock = ScheduleLock(
                cache, ttl_s=settings.celery.task_time_limit_s * SCHEDULE_CLAIM_SPANS
            )
            return await lock.claim(name, slot, owner)
        finally:
            close = getattr(cache, "close", None)
            if close is not None:
                await close()

    return create_worker(
        settings,
        runner=run,
        sources=sources,
        recalibrate=recalibrate,
        sweep=sweep,
        forecast=forecast,
        run_task=task,
        draft=draft,
        claim=claim,
        eager=eager,
    )
