"""Fixed-window limiter on the clock."""

from datetime import UTC, datetime, timedelta

import pytest

from harness.auth import RateLimitedError, RateLimiter
from harness.core import FakeClock


def test_window_resets_on_the_minute() -> None:
    clock = FakeClock(datetime(2026, 11, 30, 9, 0, 50, tzinfo=UTC))
    limiter = RateLimiter(2, clock)
    limiter.hit("a")
    limiter.hit("a")
    with pytest.raises(RateLimitedError) as info:
        limiter.hit("a")
    assert info.value.retry_after_s == 10
    clock.advance(timedelta(seconds=10))
    limiter.hit("a")
