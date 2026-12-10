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
from datetime import datetime
from typing import Any

from celery import Celery, Task
from kombu import Queue
from pydantic import JsonValue

from harness.config import Settings
from harness.core import Clock, SystemClock
from harness.jobs.schedule import last_fire, parse_cron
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
AGENTS_QUEUE = "agents"
METRIC_DRAFTS = "t2s.semantic.draft"
BEAT_METRIC_DRAFTS = "draft-metrics-from-logs"
TASK_RUN = "t2s.orchestration.run"
WORKER_LANE = "worker"
"""ORCH_BACKGROUND / ORCH_INTERACTIVE naming the worker adapter (``harness.orchestration``)."""
IN_PROCESS_BROKER = "memory://"
IN_PROCESS_BACKEND = "cache+memory://"

IngestRunner = Callable[[str, bool], Awaitable[RunSummary]]
SourceLister = Callable[[], Awaitable[Sequence[str]]]
Recalibrator = Callable[[str], Awaitable[object]]
SweepRunner = Callable[[], Awaitable[dict[str, JsonValue]]]
ForecastRunner = Callable[[], Awaitable[dict[str, JsonValue]]]
DraftRunner = Callable[[], Awaitable[dict[str, JsonValue]]]
"""Drafts metrics from every registered source's query log (P2.6); a summary per source."""
TaskRunner = Callable[[str, str], Awaitable[str]]
"""Runs a queued orchestrator task (task id, its token) in the worker; says what happened."""
ScheduleClaim = Callable[[str, datetime, str], Awaitable[bool]]
"""Claims a schedule's slot for a task id (``ScheduleLock.claim``); False: another task has it."""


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
    lanes = {settings.orchestration.background, settings.orchestration.interactive}
    if WORKER_LANE in lanes and AGENTS_QUEUE not in celery.queues:
        raise JobsConfigError(
            f"CELERY_QUEUES={','.join(celery.queues)} must include {AGENTS_QUEUE!r}: "
            "an ORCH_* lane runs its tasks on a worker there"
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
            "kwargs": {"scheduled": BEAT_INGEST_ALL},
        }
    if settings.ingest.recalibration_cron:
        beat[BEAT_RECALIBRATE] = {
            "task": RECALIBRATE,
            "schedule": parse_cron(
                settings.ingest.recalibration_cron, key="INGEST_RECALIBRATION_CRON"
            ),
            "options": {"queue": INGEST_QUEUE},
            "kwargs": {"scheduled": BEAT_RECALIBRATE},
        }
    if settings.insights.schedule_cron:
        beat[BEAT_INSIGHTS_SWEEP] = {
            "task": INSIGHTS_SWEEP,
            "schedule": parse_cron(settings.insights.schedule_cron, key="INSIGHTS_SCHEDULE_CRON"),
            "options": {"queue": INSIGHTS_QUEUE},
            "kwargs": {"scheduled": BEAT_INSIGHTS_SWEEP},
        }
    if settings.semantic.draft_schedule_cron:
        beat[BEAT_METRIC_DRAFTS] = {
            "task": METRIC_DRAFTS,
            "schedule": parse_cron(
                settings.semantic.draft_schedule_cron, key="SEMANTIC_DRAFT_SCHEDULE_CRON"
            ),
            "options": {"queue": INGEST_QUEUE},
            "kwargs": {"scheduled": BEAT_METRIC_DRAFTS},
        }
    if settings.forecast.schedule_cron:
        beat[BEAT_FORECAST_RUN] = {
            "task": FORECAST_RUN,
            "schedule": parse_cron(settings.forecast.schedule_cron, key="FORECAST_SCHEDULE_CRON"),
            "options": {"queue": FORECAST_QUEUE},
            "kwargs": {"scheduled": BEAT_FORECAST_RUN},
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
            TASK_RUN: {"queue": AGENTS_QUEUE},
            METRIC_DRAFTS: {"queue": INGEST_QUEUE},
        },
        task_time_limit=celery.task_time_limit_s,
        worker_concurrency=celery.worker_concurrency,
        worker_prefetch_multiplier=1,  # long jobs: don't let one worker hoard them
        task_acks_late=True,  # a worker that dies mid-run leaves the job for another
        task_reject_on_worker_lost=True,  # ... including one killed outright (P10.9): every
        # task here is safe to run again (see harness/jobs/README.md)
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
    run_task: TaskRunner | None = None,
    draft: DraftRunner | None = None,
    claim: ScheduleClaim | None = None,
    clock: Clock | None = None,
    eager: bool = False,
) -> Celery:
    """The worker and Beat app, with the ingestion tasks registered. ``eager`` runs tasks in
    the calling process (tests). ``run_task`` runs queued orchestrator tasks (P10.9);
    ``claim`` makes each scheduled run fire once across replicas (without it, every Beat's
    message runs)."""
    app = Celery("t2s", set_as_current=False)
    _configure(app, settings, eager=eager)
    now = (clock or SystemClock()).now

    def fires(scheduled: str | None, task_id: str | None) -> bool:
        """Whether this run should go ahead: always unless Beat sent it, and then only for
        the first task of the schedule's slot (or that same task delivered again)."""
        entry = app.conf.beat_schedule.get(scheduled) if scheduled else None
        if entry is None or claim is None:
            return True
        slot = last_fire(entry["schedule"], now(), settings.celery.timezone)
        if asyncio.run(claim(str(scheduled), slot, task_id or "")):
            return True
        log.info("%s for %s already ran on another worker; skipped", scheduled, slot)
        return False

    skipped: dict[str, JsonValue] = {"skipped": "this scheduled run already ran elsewhere"}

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

    @app.task(name=INGEST_ALL, shared=False, bind=True)
    def ingest_all(
        self: Task[Any, Any], force: bool = False, scheduled: str | None = None
    ) -> list[str]:
        """Fan out one ingestion task per registered, configured source."""
        if not fires(scheduled, self.request.id):
            return []
        ids = list(asyncio.run(sources()))
        for source_id in ids:
            ingest_source.apply_async(args=(source_id, force), queue=INGEST_QUEUE)
        return ids

    @app.task(name=RECALIBRATE, shared=False, bind=True)
    def recalibrate_all(self: Task[Any, Any], scheduled: str | None = None) -> list[str]:
        """Write a recalibration report for every registered, configured source."""
        if recalibrate is None or not fires(scheduled, self.request.id):
            return []
        ids = list(asyncio.run(sources()))
        for source_id in ids:
            asyncio.run(recalibrate(source_id))
        return ids

    @app.task(name=INSIGHTS_SWEEP, shared=False, bind=True)
    def insights_sweep(self: Task[Any, Any], scheduled: str | None = None) -> dict[str, JsonValue]:
        """Detect, re-validate and judge (P7.10); the report as JSON."""
        if sweep is None:
            return {"skipped": "no sweep is configured in this worker"}
        if not fires(scheduled, self.request.id):
            return skipped
        return asyncio.run(sweep())

    @app.task(name=FORECAST_RUN, shared=False, bind=True)
    def forecast_run(self: Task[Any, Any], scheduled: str | None = None) -> dict[str, JsonValue]:
        """Build, backtest, publish and store every forecast series (P8.8)."""
        if forecast is None:
            return {"skipped": "no forecast run is configured in this worker"}
        if not fires(scheduled, self.request.id):
            return skipped
        return asyncio.run(forecast())

    @app.task(name=METRIC_DRAFTS, shared=False, bind=True)
    def draft_metrics(self: Task[Any, Any], scheduled: str | None = None) -> dict[str, JsonValue]:
        """Draft metrics from every registered source's query log (P2.6)."""
        if draft is None:
            return {"skipped": "no metric drafting is configured in this worker"}
        if not fires(scheduled, self.request.id):
            return skipped
        return asyncio.run(draft())

    @app.task(name=TASK_RUN, shared=False)
    def orchestrated(task_id: str, token: str) -> str:
        """Run a background-lane task the API queued (P10.9); what happened, as text."""
        if run_task is None:
            raise JobsConfigError("this worker runs no orchestrator tasks")
        return asyncio.run(run_task(task_id, token))

    return app
