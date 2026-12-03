"""Cron settings become Beat schedules; bad ones fail at startup, naming the key."""

import pytest
from celery.schedules import crontab

from harness.jobs import InvalidScheduleError, parse_cron


def _fields(schedule: crontab) -> dict[str, set[int]]:
    """The expanded field sets (the Celery stubs don't declare them)."""
    names = ("minute", "hour", "day_of_month", "month_of_year", "day_of_week")
    return {name: set(getattr(schedule, name)) for name in names}


def test_daily_at_two() -> None:
    fields = _fields(parse_cron("0 2 * * *", key="INGEST_SCHEDULE_CRON"))
    assert (fields["minute"], fields["hour"]) == ({0}, {2})
    assert fields["day_of_week"] == set(range(7))
    assert fields["day_of_month"] == set(range(1, 32))


def test_ranges_steps_and_lists() -> None:
    fields = _fields(parse_cron("*/15 9-17 * * 1-5", key="K"))
    assert fields["minute"] == {0, 15, 30, 45}
    assert fields["hour"] == set(range(9, 18))
    assert fields["day_of_week"] == {1, 2, 3, 4, 5}
    assert _fields(parse_cron("0 4 1,15 * *", key="K"))["day_of_month"] == {1, 15}


@pytest.mark.parametrize(
    ("expression", "message"),
    [
        ("0 2 * *", "needs 5 fields"),
        ("0 2 * * * *", "needs 5 fields"),
        ("61 * * * *", "not a valid cron expression"),
        ("0 25 * * *", "not a valid cron expression"),
        ("x 2 * * *", "not a valid cron expression"),
    ],
)
def test_invalid_expressions_name_the_setting(expression: str, message: str) -> None:
    with pytest.raises(InvalidScheduleError, match=message) as error:
        parse_cron(expression, key="INGEST_SCHEDULE_CRON")
    assert str(error.value).startswith(f"INGEST_SCHEDULE_CRON={expression!r}")
