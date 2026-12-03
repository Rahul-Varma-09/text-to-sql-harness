"""T3 (P3.10): the CacheStore contract on the stack's Redis (MEMORY_CACHE_URL in
.env.integration), with real expiry, plus the semantic and result caches on top of it.
Needs `make infra-up`."""

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from adapter_cache_redis import RedisCacheStore, redis_cache
from app.caches import build_cache
from harness.config import load_settings
from harness.core import CacheStore, CompiledQuery, SystemClock
from harness.query import ResultCache
from harness.semantic import YamlSemanticStore
from testkit.composition import BY_CITY, BY_CITY_ROWS, execution
from testkit.contracts import CacheStoreContract
from testkit.contracts.cache import Age
from testkit.contracts.compiler import principal

pytestmark = pytest.mark.redis

REPO_ROOT = Path(__file__).resolve().parents[3]
SETTINGS = load_settings(REPO_ROOT / ".env.integration", environ={})


@pytest.fixture
async def redis() -> AsyncIterator[RedisCacheStore]:
    store = redis_cache(SETTINGS)
    yield store
    await store.close()


class TestRedisCacheStore(CacheStoreContract):
    @pytest.fixture
    def cache(self, redis: RedisCacheStore) -> CacheStore:
        return redis

    @pytest.fixture
    def age(self) -> Age:
        return asyncio.sleep


def test_the_app_picks_redis_when_memory_cache_url_is_set() -> None:
    assert isinstance(build_cache(SETTINGS), RedisCacheStore)


async def test_keys_live_under_the_prefix(redis: RedisCacheStore) -> None:
    await redis.set("probe:prefix", b"x", 30)
    raw = await redis._client.get(f"{SETTINGS.cache.key_prefix}probe:prefix")
    assert raw == b"x"
    await redis.delete(["probe:prefix"])


async def test_the_result_cache_on_redis(redis: RedisCacheStore) -> None:
    model = await YamlSemanticStore(REPO_ROOT / "semantic" / "model").load()
    plan, done = execution(BY_CITY, BY_CITY_ROWS, model)
    sql = CompiledQuery(engine="clickhouse", statement=f"SELECT 1 -- {id(redis)}")
    results = ResultCache(redis, SystemClock(), ttl_s=60)
    assert await results.get(plan, sql, principal("harness_ro")) is None
    await results.put(plan, sql, principal("harness_ro"), done.result)
    hit = await results.get(plan, sql, principal("harness_ro"))
    assert hit is not None
    assert hit.result == done.result
    assert await results.get(plan, sql, principal("harness_pune")) is None
    assert await results.invalidate_source(plan.source_id) >= 1
