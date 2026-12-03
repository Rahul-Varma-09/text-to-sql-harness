"""Cron expressions from settings (``INGEST_SCHEDULE_CRON``...) as Celery Beat schedules."""

from celery.schedules import crontab

FIELDS = ("minute", "hour", "day_of_month", "month_of_year", "day_of_week")


class InvalidScheduleError(ValueError):
    """A ``*_CRON`` setting is not a valid five-field cron expression."""


def parse_cron(expression: str, *, key: str) -> crontab:
    """``"0 2 * * *"`` -> ``crontab(minute="0", hour="2", ...)``. Errors name the setting."""
    parts = expression.split()
    if len(parts) != len(FIELDS):
        raise InvalidScheduleError(
            f"{key}={expression!r} needs 5 fields (minute hour day-of-month month day-of-week)"
        )
    try:
        schedule = crontab(**dict(zip(FIELDS, parts, strict=True)))
    except ValueError as exc:
        raise InvalidScheduleError(
            f"{key}={expression!r} is not a valid cron expression: {exc}"
        ) from exc
    return schedule
