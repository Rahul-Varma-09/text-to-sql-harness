"""CacheStore port (P3.10): short-lived bytes by key, behind the semantic and result caches.
In memory by default; Redis when MEMORY_CACHE_URL is set."""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from pydantic import PositiveInt

CACHES_ENTRY_POINT_GROUP = "t2s.caches"
"""Entry-point group of cache store factories: ``memory`` built in, ``redis`` from its adapter."""


@runtime_checkable
class CacheStore(Protocol):
    async def get(self, key: str) -> bytes | None:
        """The value, or None when missing or expired."""
        ...

    async def set(self, key: str, value: bytes, ttl_s: PositiveInt) -> None:
        """Store ``value`` for ``ttl_s`` seconds, replacing any value under ``key``."""
        ...

    async def delete(self, keys: Sequence[str]) -> None: ...

    async def delete_prefix(self, prefix: str) -> int:
        """Remove every key starting with ``prefix``; returns how many."""
        ...
