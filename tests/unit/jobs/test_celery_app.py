"""The Celery app from settings, with tasks run eagerly (no broker): queues, routes, limits,
the Beat schedule, the ingestion tasks, and how the API submits work."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import SecretStr

from app.container import build_container
from app.jobs import build_worker
from harness.config import Settings
from harness.core import (
    CatalogSource,
    FakeClock,
    FakeTable,
    IngestRun,
    InMemorySourceAdapter,
    RunStatus,
)
from harness.jobs import (
    AGENTS_QUEUE,
    BEAT_FORECAST_RUN,
    BEAT_INGEST_ALL,
    BEAT_INSIGHTS_SWEEP,
    BEAT_RECALIBRATE,
    FORECAST_QUEUE,
    FORECAST_RUN,
    INGEST_ALL,
    INGEST_QUEUE,
    INGEST_SOURCE,
    INSIGHTS_QUEUE,
    INSIGHTS_SWEEP,
    METRIC_DRAFTS,
    RECALIBRATE,
    TASK_RUN,
    CeleryJobs,
    InlineJobs,
    JobsConfigError,
    create_producer,
    create_worker,
)
from harness.knowledge import RunInProgressError, RunSummary
from harness.observability import Telemetry

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def _scheduled(settings: Settings, cron: str | None = "0 2 * * *") -> Settings:
    return settings.model_copy(
        update={"ingest": settings.ingest.model_copy(update={"schedule_cron": cron})}
    )


def _summary(source_id: str) -> RunSummary:
    return RunSummary(
        run=IngestRun(run_id="run-1", source_id=source_id, started_at=NOW),
        new=(),
        changed=(),
        unchanged=0,
        removed=(),
        processed=(),
    )


class Calls:
    def __init__(self, sources: Sequence[str] = ()) -> None:
        self.runs: list[tuple[str, bool]] = []
        self.sources = list(sources)
        self.busy: set[str] = set()

    async def run(self, source_id: str, force: bool) -> RunSummary:
        if source_id in self.busy:
            raise RunInProgressError(f"a run of {source_id!r} is already in progress")
        self.runs.append((source_id, force))
        return _summary(source_id)

    async def list(self) -> Sequence[str]:
        return self.sources


def test_queues_routes_and_limits_come_from_settings(settings: Settings) -> None:
    conf = create_producer(settings).conf
    assert [q.name for q in conf.task_queues] == [
        settings.celery.default_queue,
        *settings.celery.queues,
    ]
    assert conf.task_default_queue == settings.celery.default_queue
    assert conf.task_routes == {
        INGEST_SOURCE: {"queue": INGEST_QUEUE},
        INGEST_ALL: {"queue": INGEST_QUEUE},
        RECALIBRATE: {"queue": INGEST_QUEUE},
        INSIGHTS_SWEEP: {"queue": INSIGHTS_QUEUE},
        FORECAST_RUN: {"queue": FORECAST_QUEUE},
        TASK_RUN: {"queue": AGENTS_QUEUE},
        METRIC_DRAFTS: {"queue": INGEST_QUEUE},
    }
    assert conf.task_time_limit == settings.celery.task_time_limit_s
    assert conf.worker_concurrency == settings.celery.worker_concurrency
    assert str(conf.timezone) == settings.celery.timezone
    assert (conf.task_acks_late, conf.worker_prefetch_multiplier) == (True, 1)
    assert conf.task_reject_on_worker_lost  # a killed worker's task goes back on the queue
    assert conf.broker_url == "memory://"  # no broker configured: in-process transport
    assert conf.beat_schedule == {}  # .env.test leaves INGEST_SCHEDULE_CRON empty


def test_the_beat_schedule_comes_from_the_cron_setting(settings: Settings) -> None:
    beat = create_producer(_scheduled(settings, "30 1 * * 1-5")).conf.beat_schedule
    entry = beat[BEAT_INGEST_ALL]
    assert (entry["task"], entry["options"]) == (INGEST_ALL, {"queue": INGEST_QUEUE})
    assert entry["kwargs"] == {"scheduled": BEAT_INGEST_ALL}  # the task knows its schedule
    assert (entry["schedule"].minute, entry["schedule"].hour) == ({30}, {1})


def test_the_ingest_queue_must_be_configured(settings: Settings) -> None:
    without = settings.model_copy(
        update={"celery": settings.celery.model_copy(update={"queues": ("insights",)})}
    )
    with pytest.raises(JobsConfigError, match="CELERY_QUEUES=insights must include 'ingest'"):
        create_producer(without)


def _swept(settings: Settings, cron: str | None = "30 3 * * *") -> Settings:
    return settings.model_copy(
        update={"insights": settings.insights.model_copy(update={"schedule_cron": cron})}
    )


def test_the_insights_sweep_is_scheduled_on_its_queue(settings: Settings) -> None:
    beat = create_producer(_swept(settings, "15 4 * * 0")).conf.beat_schedule
    entry = beat[BEAT_INSIGHTS_SWEEP]
    assert (entry["task"], entry["options"]) == (INSIGHTS_SWEEP, {"queue": INSIGHTS_QUEUE})
    assert (entry["schedule"].minute, entry["schedule"].hour) == ({15}, {4})
    assert entry["schedule"].day_of_week == {0}
    assert BEAT_INSIGHTS_SWEEP not in create_producer(_swept(settings, None)).conf.beat_schedule


def test_a_scheduled_sweep_needs_the_insights_queue(settings: Settings) -> None:
    without = _swept(settings).model_copy(
        update={"celery": settings.celery.model_copy(update={"queues": ("ingest",)})}
    )
    with pytest.raises(JobsConfigError, match="must include 'insights'"):
        create_producer(without)
    create_producer(without.model_copy(update={"insights": settings.insights}))  # unscheduled: fine


@pytest.mark.parametrize("cron", ["30 3 * *", "every night"])
def test_a_malformed_sweep_schedule_is_refused(settings: Settings, cron: str) -> None:
    from pydantic import ValidationError

    from harness.config import InsightsSettings

    with pytest.raises(ValidationError, match="needs 5 cron fields"):
        InsightsSettings.model_validate(
            settings.insights.model_dump(by_alias=True) | {"INSIGHTS_SCHEDULE_CRON": cron}
        )


def test_a_sweep_cron_beat_cant_read_names_its_setting(settings: Settings) -> None:
    from harness.jobs import InvalidScheduleError

    with pytest.raises(InvalidScheduleError, match="INSIGHTS_SCHEDULE_CRON"):
        create_producer(_swept(settings, "61 3 * * *"))


def test_the_sweep_runs_eagerly(settings: Settings) -> None:
    calls = Calls()
    ran: list[int] = []

    async def sweep() -> dict[str, Any]:
        ran.append(1)
        return {"sweep_id": "sweep-1", "findings": 3}

    app = create_worker(settings, runner=calls.run, sources=calls.list, sweep=sweep, eager=True)
    assert app.tasks[INSIGHTS_SWEEP].delay().get() == {"sweep_id": "sweep-1", "findings": 3}
    assert ran == [1]
    bare = create_worker(settings, runner=calls.run, sources=calls.list, eager=True)
    assert "skipped" in bare.tasks[INSIGHTS_SWEEP].delay().get()


def _forecast_at(settings: Settings, cron: str | None) -> Settings:
    return settings.model_copy(
        update={"forecast": settings.forecast.model_copy(update={"schedule_cron": cron})}
    )


def test_the_forecast_run_is_scheduled_on_its_queue(settings: Settings) -> None:
    beat = create_producer(_forecast_at(settings, "0 4 * * 1")).conf.beat_schedule
    entry = beat[BEAT_FORECAST_RUN]
    assert (entry["task"], entry["options"]) == (FORECAST_RUN, {"queue": FORECAST_QUEUE})
    assert (entry["schedule"].minute, entry["schedule"].hour) == ({0}, {4})
    assert entry["schedule"].day_of_week == {1}
    assert BEAT_FORECAST_RUN not in create_producer(settings).conf.beat_schedule  # .env.test: off


def test_a_scheduled_forecast_needs_the_forecast_queue(settings: Settings) -> None:
    without = _forecast_at(settings, "0 4 * * 1").model_copy(
        update={"celery": settings.celery.model_copy(update={"queues": ("ingest", "insights")})}
    )
    with pytest.raises(JobsConfigError, match="must include 'forecast'"):
        create_producer(without)


def test_a_malformed_forecast_schedule_is_refused(settings: Settings) -> None:
    from pydantic import ValidationError

    from harness.config import ForecastSettings

    with pytest.raises(ValidationError, match="needs 5 cron fields"):
        ForecastSettings.model_validate(
            settings.forecast.model_dump(by_alias=True) | {"FORECAST_SCHEDULE_CRON": "weekly"}
        )


def test_the_forecast_runs_eagerly(settings: Settings) -> None:
    calls = Calls()

    async def forecast() -> dict[str, Any]:
        return {"published": [{"spec_id": "weekly-revenue", "status": "ok"}]}

    app = create_worker(
        settings, runner=calls.run, sources=calls.list, forecast=forecast, eager=True
    )
    assert app.tasks[FORECAST_RUN].delay().get()["published"][0]["spec_id"] == "weekly-revenue"
    bare = create_worker(settings, runner=calls.run, sources=calls.list, eager=True)
    assert "skipped" in bare.tasks[FORECAST_RUN].delay().get()


def test_broker_and_backend_come_from_settings(settings: Settings) -> None:
    celery = settings.celery.model_copy(
        update={
            "broker_url": SecretStr("redis://broker:6379/0"),
            "result_backend": SecretStr("redis://broker:6379/1"),
        }
    )
    conf = create_producer(settings.model_copy(update={"celery": celery})).conf
    assert (conf.broker_url, conf.result_backend) == (
        "redis://broker:6379/0",
        "redis://broker:6379/1",
    )


def test_ingest_source_runs_eagerly(settings: Settings) -> None:
    calls = Calls()
    app = create_worker(settings, runner=calls.run, sources=calls.list, eager=True)
    result = app.tasks[INGEST_SOURCE].delay("dw_ch", True).get()
    assert calls.runs == [("dw_ch", True)]
    assert result["run"]["source_id"] == "dw_ch"


def test_a_run_in_progress_is_skipped_not_failed(settings: Settings) -> None:
    calls = Calls()
    calls.busy.add("dw_ch")
    app = create_worker(settings, runner=calls.run, sources=calls.list, eager=True)
    result = app.tasks[INGEST_SOURCE].delay("dw_ch").get()
    assert result == {"source_id": "dw_ch", "skipped": "a run of 'dw_ch' is already in progress"}


def test_ingest_all_fans_out_one_task_per_source(settings: Settings) -> None:
    calls = Calls(["dw_ch", "ops_ch"])
    app = create_worker(settings, runner=calls.run, sources=calls.list, eager=True)
    assert app.tasks[INGEST_ALL].delay().get() == ["dw_ch", "ops_ch"]
    assert calls.runs == [("dw_ch", False), ("ops_ch", False)]


async def test_inline_jobs_run_in_the_request() -> None:
    calls = Calls()
    ticket = await InlineJobs(calls.run).submit_ingest("dw_ch", force=False)
    assert (ticket.state, ticket.run) == ("succeeded", _summary("dw_ch"))
    assert ticket.job_id.startswith("inline-")


async def test_celery_jobs_queue_by_name(settings: Settings) -> None:
    producer = create_producer(settings)  # in-process transport: sent, not executed
    ticket = await CeleryJobs(producer).submit_ingest("dw_ch", force=True)
    assert (ticket.state, ticket.run) == ("queued", None)
    assert len(ticket.job_id) == 36


def test_the_container_picks_celery_only_with_a_broker(
    settings: Settings, telemetry: Telemetry
) -> None:
    assert build_container(settings, telemetry=telemetry).jobs.mode == "inline"
    brokered = settings.model_copy(
        update={"celery": settings.celery.model_copy(update={"broker_url": SecretStr("memory://")})}
    )
    assert build_container(brokered, telemetry=telemetry).jobs.mode == "celery"


def test_the_worker_runs_real_ingestion(settings: Settings, telemetry: Telemetry) -> None:
    """The app's worker composition, eagerly, on a registered in-memory source."""
    clock = FakeClock(NOW)
    table = FakeTable(
        namespace="silver",
        name="sz_region",
        columns=(("fc_code", "String"), ("city", "String")),
        rows=(("FC00001", "Pune"),),
    )
    container = build_container(
        settings,
        telemetry=telemetry,
        clock=clock,
        source_adapters=lambda sid, _: InMemorySourceAdapter(sid, [table], clock=clock),
    )
    unregistered = build_worker(settings, containers=lambda: container, eager=True)
    assert unregistered.tasks[INGEST_ALL].delay().get() == []  # nothing registered yet

    asyncio.run(
        container.stores.catalog.upsert_source(
            CatalogSource(
                source_id="dw_ch",
                engine="memory",
                display_name="Warehouse",
                created_at=NOW,
                updated_at=NOW,
            )
        )
    )
    assert unregistered.tasks[INGEST_ALL].delay().get() == ["dw_ch"]
    latest = asyncio.run(container.stores.catalog.latest_run("dw_ch"))
    assert latest is not None
    assert latest.status is RunStatus.SUCCEEDED
    assert latest.stats["objects"] == 1
    # the worker brings what follows the catalog up to date: the new table has a card
    stored = asyncio.run(container.vectors.ids("cards"))  # card id + "#" + content hash
    assert "table:dw_ch.silver.sz_region" in {i.partition("#")[0] for i in stored}


def test_recalibration_is_scheduled_and_runs_per_source(settings: Settings) -> None:
    scheduled = settings.model_copy(
        update={"ingest": settings.ingest.model_copy(update={"recalibration_cron": "0 3 * * 1"})}
    )
    beat = create_producer(scheduled).conf.beat_schedule
    entry = beat[BEAT_RECALIBRATE]
    assert (entry["task"], entry["options"]) == (RECALIBRATE, {"queue": INGEST_QUEUE})
    assert BEAT_RECALIBRATE not in create_producer(settings).conf.beat_schedule  # empty = off

    calls = Calls(["dw_ch", "ops_ch"])
    reported: list[str] = []

    async def recalibrate(source_id: str) -> object:
        reported.append(source_id)
        return None

    app = create_worker(
        settings, runner=calls.run, sources=calls.list, recalibrate=recalibrate, eager=True
    )
    assert app.tasks[RECALIBRATE].delay().get() == ["dw_ch", "ops_ch"]
    assert reported == ["dw_ch", "ops_ch"]
