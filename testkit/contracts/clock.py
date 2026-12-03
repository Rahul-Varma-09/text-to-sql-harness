"""Contract for the Clock port."""

from datetime import timedelta

import pytest

from harness.core import Clock


class ClockContract:
    @pytest.fixture
    def clock(self) -> Clock:
        raise NotImplementedError("override the `clock` fixture")

    def test_satisfies_the_port(self, clock: Clock) -> None:
        assert isinstance(clock, Clock)

    def test_now_is_utc(self, clock: Clock) -> None:
        assert clock.now().utcoffset() == timedelta(0)

    def test_time_never_goes_backwards(self, clock: Clock) -> None:
        readings = [clock.now() for _ in range(5)]
        assert readings == sorted(readings)
