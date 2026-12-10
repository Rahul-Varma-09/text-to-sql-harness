"""T1: a scheduled run fires once across replicas (P10.9). Every Beat replica sends the
schedule's message; the first task of the slot claims it in the shared cache and runs, the
others skip. The same task delivered again (its worker cut off) runs again; a run asked for
by hand is never held back."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pytest
from celery import Celery

from harness.config import Settings
from harness.core import FakeClock, InMemoryCacheStore
from harness.jobs import (
    BEAT_FORECAST_RUN,
    BEAT_INSIGHTS_SWEEP,
    FORECAST_RUN,
    INSIGHTS_SWEEP,
    ScheduleLock,
    create_worker,
    last_fire,
    parse_cron,
)
from harness.knowledge import RunSummary

NOW = datetime(2026, 12, 10, 9, 17, 42, tzinfo=UTC)  # a Thursday


def test_the_slot_is_the_last_time_the_schedule_fired() -> None:
    daily = parse_cron("30 3 * * *", key="X")
    assert last_fire(daily, NOW, "UTC") == datetime(2026, 12, 10, 3, 30, tzinfo=UTC)
    mondays = parse_cron("0 4 * * 1", key="X")
    assert last_fire(mondays, NOW, "UTC") == datetime(2026, 12, 7, 4, 0, tzinfo=UTC)
    sundays = parse_cron("15 4 * * 0", key="X")
    assert last_fire(sundays, NOW, "UTC") == datetime(2026, 12, 6, 4, 15, tzinfo=UTC)
    on_the_minute = parse_cron("17 9 * * *", key="X")
    assert last_fire(on_the_minute, NOW, "UTC") == datetime(2026, 12, 10, 9, 17, tzinfo=UTC)


def test_the_slot_is_read_in_the_schedules_zone() -> None:
    # 03:30 in Kolkata is 22:00 UTC the day before
    daily = parse_cron("30 3 * * *", key="X")
    assert last_fire(daily, NOW, "Asia/Kolkata") == datetime(2026, 12, 9, 22, 0, tzinfo=UTC)


async def test_the_first_task_of_a_slot_claims_it() -> None:
    lock = ScheduleLock(InMemoryCacheStore(FakeClock(NOW)), ttl_s=60)
    slot = datetime(2026, 12, 10, 3, 30, tzinfo=UTC)
    assert await lock.claim("insights-sweep", slot, "task-a")
    assert not await lock.claim("insights-sweep", slot, "task-b")  # another replica's message
    assert await lock.claim("insights-sweep", slot, "task-a")  # task-a delivered again
    later = datetime(2026, 12, 11, 3, 30, tzinfo=UTC)
    assert await lock.claim("insights-sweep", later, "task-c")  # the next slot is free
    assert await lock.claim("forecast-run", slot, "task-d")  # and so are other schedules


async def _no_ingest(source_id: str, force: bool) -> RunSummary:
    raise AssertionError("not part of this test")


async def _no_sources() -> Sequence[str]:
    return []


def _scheduled(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "insights": settings.insights.model_copy(update={"schedule_cron": "30 3 * * *"}),
            "forecast": settings.forecast.model_copy(update={"schedule_cron": "0 4 * * 1"}),
        }
    )


class Replicas:
    """Two worker apps, as two hosts would run, sharing only the cache."""

    def __init__(self, settings: Settings) -> None:
        clock = FakeClock(NOW)
        lock = ScheduleLock(InMemoryCacheStore(clock), ttl_s=3600)
        self.sweeps = 0
        self.forecasts = 0

        async def sweep() -> dict[str, Any]:
            self.sweeps += 1
            return {"sweep_id": f"sweep-{self.sweeps}"}

        async def forecast() -> dict[str, Any]:
            self.forecasts += 1
            return {"published": []}

        self.apps: list[Celery] = [
            create_worker(
                _scheduled(settings),
                runner=_no_ingest,
                sources=_no_sources,
                sweep=sweep,
                forecast=forecast,
                claim=lock.claim,
                clock=clock,
                eager=True,
            )
            for _ in range(2)
        ]


@pytest.mark.parametrize(
    ("task", "schedule"), [(INSIGHTS_SWEEP, BEAT_INSIGHTS_SWEEP), (FORECAST_RUN, BEAT_FORECAST_RUN)]
)
def test_two_workers_fire_a_schedule_once(settings: Settings, task: str, schedule: str) -> None:
    replicas = Replicas(settings)
    beat = {"scheduled": schedule}  # what each Beat replica's message carries
    results = [app.tasks[task].apply_async(kwargs=beat).get() for app in replicas.apps]
    assert (replicas.sweeps + replicas.forecasts) == 1
    assert results[1] == {"skipped": "this scheduled run already ran elsewhere"}


def test_the_same_scheduled_task_delivered_again_runs_again(settings: Settings) -> None:
    replicas = Replicas(settings)
    beat = {"scheduled": BEAT_INSIGHTS_SWEEP}
    first, second = replicas.apps
    first.tasks[INSIGHTS_SWEEP].apply_async(kwargs=beat, task_id="beat-msg-1").get()
    # its worker was cut off; the broker hands the same message to the other worker
    second.tasks[INSIGHTS_SWEEP].apply_async(kwargs=beat, task_id="beat-msg-1").get()
    assert replicas.sweeps == 2


def test_a_run_asked_for_by_hand_always_runs(settings: Settings) -> None:
    replicas = Replicas(settings)
    beat = {"scheduled": BEAT_INSIGHTS_SWEEP}
    replicas.apps[0].tasks[INSIGHTS_SWEEP].apply_async(kwargs=beat).get()
    replicas.apps[1].tasks[INSIGHTS_SWEEP].delay().get()  # celery call / the admin's button
    assert replicas.sweeps == 2
