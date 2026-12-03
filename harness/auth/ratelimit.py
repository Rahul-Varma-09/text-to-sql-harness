"""Fixed-window rate limit per client, on the Clock. Per process: a shared limiter (Redis)
replaces it when the API runs as several processes."""

from harness.auth.errors import RateLimitedError
from harness.core import Clock

WINDOW_S = 60


class RateLimiter:
    def __init__(self, limit_per_min: int, clock: Clock) -> None:
        self._limit = limit_per_min
        self._clock = clock
        self._windows: dict[str, tuple[int, int]] = {}

    def hit(self, key: str) -> None:
        """Count one attempt for ``key``; raise RateLimitedError past the limit."""
        now = int(self._clock.now().timestamp())
        window = now - now % WINDOW_S
        self._windows = {k: v for k, v in self._windows.items() if v[0] == window}
        _, count = self._windows.get(key, (window, 0))
        if count >= self._limit:
            raise RateLimitedError(retry_after_s=window + WINDOW_S - now)
        self._windows[key] = (window, count + 1)
