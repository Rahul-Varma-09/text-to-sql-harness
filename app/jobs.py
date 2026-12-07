"""Composition for background jobs: the worker's Celery app, with tasks that build the
services they need for each run and release them afterwards."""

from collections.abc import Callable, Sequence

from celery import Celery
from pydantic import JsonValue

from app.container import Container, build_container
from harness.config import Settings
from harness.jobs import create_worker
from harness.knowledge import RunSummary, release
from harness.observability import Telemetry, configure_tracing

ContainerFactory = Callable[[], Container]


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
            await container.stores.close()
            await release(container.vectors)

    async def sources() -> Sequence[str]:
        container = make()
        await container.stores.open()
        try:
            views = await container.sources.list()
        finally:
            await container.stores.close()
        return [v.source_id for v in views if v.registered and v.configured]

    async def recalibrate(source_id: str) -> object:
        container = make()
        await container.stores.open()
        try:
            return await container.calibration.record(source_id)
        finally:
            await container.stores.close()

    async def sweep() -> dict[str, JsonValue]:
        container = make()
        await container.stores.open()
        try:
            report = await container.sweep.run(container.semantic.model)
            return report.model_dump(mode="json")
        finally:
            await container.stores.close()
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
            await container.stores.close()
            await container.source_pool.close()

    return create_worker(
        settings,
        runner=run,
        sources=sources,
        recalibrate=recalibrate,
        sweep=sweep,
        forecast=forecast,
        eager=eager,
    )
