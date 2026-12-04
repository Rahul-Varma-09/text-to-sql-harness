"""In-memory CacheStore; expiry follows the injected clock, so tests can age entries."""

from collections.abc import Sequence
from datetime import datetime, timedelta

from harness.core.clock import SystemClock
from harness.core.ports.clock import Clock


class InMemoryCacheStore:
    def __init__(self, clock: Clock | None = None) -> None:
        self._clock = clock or SystemClock()
        self._entries: dict[str, tuple[bytes, datetime]] = {}

    async def get(self, key: str) -> bytes | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        value, expires = entry
        if self._clock.now() >= expires:
            del self._entries[key]
            return None
        return value

    async def set(self, key: str, value: bytes, ttl_s: int) -> None:
        if ttl_s < 1:
            raise ValueError("ttl_s must be positive")
        self._entries[key] = (value, self._clock.now() + timedelta(seconds=ttl_s))

    async def delete(self, keys: Sequence[str]) -> None:
        for key in keys:
            self._entries.pop(key, None)

    async def delete_prefix(self, prefix: str) -> int:
        doomed = [k for k in self._entries if k.startswith(prefix)]
        for key in doomed:
            del self._entries[key]
        return len(doomed)

    async def incr(self, key: str, amount: int, ttl_s: int) -> int:
        if ttl_s < 1:
            raise ValueError("ttl_s must be positive")
        current = await self.get(key)  # drops an expired entry
        if current is None:
            total, expires = amount, self._clock.now() + timedelta(seconds=ttl_s)
        else:
            total, expires = int(current) + amount, self._entries[key][1]
        self._entries[key] = (str(total).encode(), expires)
        return total
