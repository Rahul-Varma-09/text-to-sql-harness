"""Cron expressions from settings (``INGEST_SCHEDULE_CRON``...) as Celery Beat schedules, and
the lock that makes each scheduled run fire once across replicas (P10.9)."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from celery.schedules import crontab
from pydantic import PositiveInt

from harness.core import CacheStore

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


LOOKBACK_MINUTES = 31 * 24 * 60
"""How far back ``last_fire`` looks: a month covers every five-field schedule but a yearly one."""


def _matches(schedule: crontab, at: datetime) -> bool:
    # the expanded fields (sets of ints) Celery keeps on the instance; its stubs don't list them
    fields: dict[str, set[int]] = vars(schedule)
    # Celery's day_of_week counts from Sunday = 0; Python's weekday() from Monday = 0
    return (
        at.minute in fields["minute"]
        and at.hour in fields["hour"]
        and (at.weekday() + 1) % 7 in fields["day_of_week"]
        and at.day in fields["day_of_month"]
        and at.month in fields["month_of_year"]
    )


def last_fire(schedule: crontab, now: datetime, timezone: str) -> datetime:
    """When ``schedule`` last fired at or before ``now`` (in ``timezone``, as Beat reads it),
    as UTC: the slot a scheduled run belongs to, however late a worker picks it up. Falls back
    to ``now``'s minute when it hasn't fired in the last month."""
    local = now.astimezone(ZoneInfo(timezone)).replace(second=0, microsecond=0)
    at = local
    for _ in range(LOOKBACK_MINUTES):
        if _matches(schedule, at):
            return at.astimezone(UTC)
        at -= timedelta(minutes=1)
    return local.astimezone(UTC)


class ScheduleLock:
    """Each scheduled run fires once, however many Beat (or worker) replicas send it: the
    first task for a schedule's slot claims ``schedule:<name>:<slot>`` in the shared cache
    (an atomic increment, under CACHE_KEY_PREFIX) and records its task id; another task for
    the same slot skips. The same task delivered again (a worker cut off mid-run) finds its
    own id and runs again."""

    def __init__(self, cache: CacheStore, *, ttl_s: PositiveInt) -> None:
        self._cache = cache
        self._ttl = ttl_s

    async def claim(self, name: str, slot: datetime, owner: str) -> bool:
        key = f"schedule:{name}:{slot:%Y%m%dT%H%MZ}"
        if await self._cache.incr(key, 1, self._ttl) == 1:
            await self._cache.set(f"{key}:owner", owner.encode(), self._ttl)
            return True
        held = await self._cache.get(f"{key}:owner")
        return held is not None and held.decode() == owner
