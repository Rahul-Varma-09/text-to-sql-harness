"""Controllable clock for tests."""

from datetime import UTC, datetime, timedelta


class FakeClock:
    """Returns a set time; ``tick`` advances it after every ``now()`` call."""

    def __init__(self, start: datetime, tick: timedelta = timedelta(0)) -> None:
        if start.tzinfo is None:
            raise ValueError("FakeClock needs a timezone-aware start")
        if tick < timedelta(0):
            raise ValueError("tick must not be negative")
        self._now = start.astimezone(UTC)
        self._tick = tick

    def now(self) -> datetime:
        current = self._now
        self._now += self._tick
        return current

    def advance(self, delta: timedelta) -> None:
        if delta < timedelta(0):
            raise ValueError("time only moves forward")
        self._now += delta
