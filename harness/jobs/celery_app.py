"""The Celery application: queues and routes from settings, the ingestion tasks and the
insights sweep (P7.10), the Beat schedule.

Tasks never import the app layer. The composition root hands in coroutines: one runs
ingestion for a source, one lists the sources to sweep, one runs the insights sweep. A
worker builds its own services per task, so nothing created on one event loop is reused
on another.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from celery import Celery
from kombu import Queue
from pydantic import JsonValue

from harness.config import Settings
from harness.jobs.schedule import parse_cron
from harness.knowledge import RunInProgressError, RunSummary

log = logging.getLogger(__name__)

INGEST_QUEUE = "ingest"
INGEST_SOURCE = "t2s.ingest.source"
INGEST_ALL = "t2s.ingest.all"
RECALIBRATE = "t2s.ingest.recalibrate"
BEAT_INGEST_ALL = "ingest-all-sources"
BEAT_RECALIBRATE = "recalibrate-tier-thresholds"
INSIGHTS_QUEUE = "insights"
INSIGHTS_SWEEP = "t2s.insights.sweep"
BEAT_INSIGHTS_SWEEP = "insights-sweep"
FORECAST_QUEUE = "forecast"
FORECAST_RUN = "t2s.forecast.run"
BEAT_FORECAST_RUN = "forecast-run"
IN_PROCESS_BROKER = "memory://"
IN_PROCESS_BACKEND = "cache+memory://"

IngestRunner = Callable[[str, bool], Awaitable[RunSummary]]
SourceLister = Callable[[], Awaitable[Sequence[str]]]
Recalibrator = Callable[[str], Awaitable[object]]
SweepRunner = Callable[[], Awaitable[dict[str, JsonValue]]]
ForecastRunner = Callable[[], Awaitable[dict[str, JsonValue]]]


class JobsConfigError(ValueError):
    """The CELERY_* settings can't serve the tasks this release defines."""


def _configure(app: Celery, settings: Settings, *, eager: bool) -> None:
    celery = settings.celery
    if INGEST_QUEUE not in celery.queues:
        raise JobsConfigError(
            f"CELERY_QUEUES={','.join(celery.queues)} must include {INGEST_QUEUE!r}: "
            "ingestion tasks are routed there"
        )
    if settings.insights.schedule_cron and INSIGHTS_QUEUE not in celery.queues:
        raise JobsConfigError(
            f"CELERY_QUEUES={','.join(celery.queues)} must include {INSIGHTS_QUEUE!r}: "
            "INSIGHTS_SCHEDULE_CRON schedules the sweep there"
        )
    if settings.forecast.schedule_cron and FORECAST_QUEUE not in celery.queues:
        raise JobsConfigError(
            f"CELERY_QUEUES={','.join(celery.queues)} must include {FORECAST_QUEUE!r}: "
            "FORECAST_SCHEDULE_CRON schedules the forecast run there"
        )
    names = dict.fromkeys([celery.default_queue, *celery.queues])
    beat: dict[str, Any] = {}
    if settings.ingest.schedule_cron:
        beat[BEAT_INGEST_ALL] = {
            "task": INGEST_ALL,
            "schedule": parse_cron(settings.ingest.schedule_cron, key="INGEST_SCHEDULE_CRON"),
            "options": {"queue": INGEST_QUEUE},
        }
    if settings.ingest.recalibration_cron:
        beat[BEAT_RECALIBRATE] = {
            "task": RECALIBRATE,
            "schedule": parse_cron(
                settings.ingest.recalibration_cron, key="INGEST_RECALIBRATION_CRON"
            ),
            "options": {"queue": INGEST_QUEUE},
        }
    if settings.insights.schedule_cron:
        beat[BEAT_INSIGHTS_SWEEP] = {
            "task": INSIGHTS_SWEEP,
            "schedule": parse_cron(settings.insights.schedule_cron, key="INSIGHTS_SCHEDULE_CRON"),
            "options": {"queue": INSIGHTS_QUEUE},
        }
    if settings.forecast.schedule_cron:
        beat[BEAT_FORECAST_RUN] = {
            "task": FORECAST_RUN,
            "schedule": parse_cron(settings.forecast.schedule_cron, key="FORECAST_SCHEDULE_CRON"),
            "options": {"queue": FORECAST_QUEUE},
        }
    app.conf.update(
        broker_url=celery.broker_url.get_secret_value() if celery.broker_url else IN_PROCESS_BROKER,
        result_backend=(
            celery.result_backend.get_secret_value()
            if celery.result_backend
            else IN_PROCESS_BACKEND
        ),
        task_default_queue=celery.default_queue,
        task_queues=[Queue(name) for name in names],
        task_routes={
            INGEST_SOURCE: {"queue": INGEST_QUEUE},
            INGEST_ALL: {"queue": INGEST_QUEUE},
            RECALIBRATE: {"queue": INGEST_QUEUE},
            INSIGHTS_SWEEP: {"queue": INSIGHTS_QUEUE},
            FORECAST_RUN: {"queue": FORECAST_QUEUE},
        },
        task_time_limit=celery.task_time_limit_s,
        worker_concurrency=celery.worker_concurrency,
        worker_prefetch_multiplier=1,  # long jobs: don't let one worker hoard them
        task_acks_late=True,  # a worker that dies mid-run leaves the job for another
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        timezone=celery.timezone,
        enable_utc=True,
        beat_schedule=beat,
        task_always_eager=eager,
        task_eager_propagates=eager,
        broker_connection_retry_on_startup=True,
    )


def create_producer(settings: Settings) -> Celery:
    """A Celery app that only sends tasks by name (the API process)."""
    app = Celery("t2s", set_as_current=False)
    _configure(app, settings, eager=False)

    return app


def create_worker(
    settings: Settings,
    *,
    runner: IngestRunner,
    sources: SourceLister,
    recalibrate: Recalibrator | None = None,
    sweep: SweepRunner | None = None,
    forecast: ForecastRunner | None = None,
    eager: bool = False,
) -> Celery:
    """The worker and Beat app, with the ingestion tasks registered. ``eager`` runs tasks in
    the calling process (tests)."""
    app = Celery("t2s", set_as_current=False)
    _configure(app, settings, eager=eager)

    # shared=False: a shared task would be attached to every Celery app created later in the
    # process, binding them all to this app's runner
    @app.task(name=INGEST_SOURCE, shared=False)
    def ingest_source(source_id: str, force: bool = False) -> dict[str, JsonValue]:
        try:
            summary = asyncio.run(runner(source_id, force))
        except RunInProgressError as exc:
            log.info("skipped ingestion of %s: %s", source_id, exc)
            return {"source_id": source_id, "skipped": str(exc)}
        return summary.model_dump(mode="json")

    @app.task(name=INGEST_ALL, shared=False)
    def ingest_all(force: bool = False) -> list[str]:
        """Fan out one ingestion task per registered, configured source."""
        ids = list(asyncio.run(sources()))
        for source_id in ids:
            ingest_source.apply_async(args=(source_id, force), queue=INGEST_QUEUE)
        return ids

    @app.task(name=RECALIBRATE, shared=False)
    def recalibrate_all() -> list[str]:
        """Write a recalibration report for every registered, configured source."""
        if recalibrate is None:
            return []
        ids = list(asyncio.run(sources()))
        for source_id in ids:
            asyncio.run(recalibrate(source_id))
        return ids

    @app.task(name=INSIGHTS_SWEEP, shared=False)
    def insights_sweep() -> dict[str, JsonValue]:
        """Detect, re-validate and judge (P7.10); the report as JSON."""
        if sweep is None:
            return {"skipped": "no sweep is configured in this worker"}
        return asyncio.run(sweep())

    @app.task(name=FORECAST_RUN, shared=False)
    def forecast_run() -> dict[str, JsonValue]:
        """Build, backtest, publish and store every forecast series (P8.8)."""
        if forecast is None:
            return {"skipped": "no forecast run is configured in this worker"}
        return asyncio.run(forecast())

    return app
