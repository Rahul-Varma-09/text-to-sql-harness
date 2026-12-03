"""Selects the cache store: Redis (the ``t2s.caches`` entry point ``redis``) when
MEMORY_CACHE_URL is set, so every API worker shares it; otherwise in memory, per process."""

from importlib.metadata import entry_points

from harness.config import Settings
from harness.core import CACHES_ENTRY_POINT_GROUP, CacheStore, InMemoryCacheStore


class UnknownCacheError(RuntimeError):
    """MEMORY_CACHE_URL is set but no cache adapter for it is installed."""


def memory_cache(settings: Settings) -> CacheStore:
    """The ``memory`` cache: this process only, lost on restart."""
    del settings
    return InMemoryCacheStore()


def build_cache(settings: Settings) -> CacheStore:
    name = "redis" if settings.stores.memory_cache_url is not None else "memory"
    matches = entry_points(group=CACHES_ENTRY_POINT_GROUP, name=name)
    if not matches:
        raise UnknownCacheError(f"no {name} cache store is installed")
    factory = next(iter(matches)).load()
    store: CacheStore = factory(settings)
    return store
