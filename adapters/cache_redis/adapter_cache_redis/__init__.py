"""CacheStore on Redis, selected when MEMORY_CACHE_URL is set (``t2s.caches`` entry point
``redis``). Every key is stored under CACHE_KEY_PREFIX, so the cache can share a Redis server
with Celery without colliding; ``delete_prefix`` scans (never ``KEYS``) and unlinks in
batches, so it doesn't block the server."""

from collections.abc import Sequence

from redis.asyncio import Redis

from harness.config import Settings

SCAN_BATCH = 500


class RedisCacheStore:
    def __init__(self, client: Redis, key_prefix: str) -> None:
        self._client = client
        self._prefix = key_prefix

    def _key(self, key: str) -> str:
        return f"{self._prefix}{key}"

    async def get(self, key: str) -> bytes | None:
        value = await self._client.get(self._key(key))
        if value is None:
            return None
        return value if isinstance(value, bytes) else str(value).encode()

    async def set(self, key: str, value: bytes, ttl_s: int) -> None:
        if ttl_s < 1:
            raise ValueError("ttl_s must be positive")
        await self._client.set(self._key(key), value, ex=ttl_s)

    async def delete(self, keys: Sequence[str]) -> None:
        if keys:
            await self._client.unlink(*(self._key(k) for k in keys))

    async def delete_prefix(self, prefix: str) -> int:
        removed = 0
        batch: list[bytes] = []
        async for key in self._client.scan_iter(match=f"{self._key(prefix)}*", count=SCAN_BATCH):
            batch.append(key)
            if len(batch) >= SCAN_BATCH:
                removed += int(await self._client.unlink(*batch))
                batch.clear()
        if batch:
            removed += int(await self._client.unlink(*batch))
        return removed

    async def incr(self, key: str, amount: int, ttl_s: int) -> int:
        if ttl_s < 1:
            raise ValueError("ttl_s must be positive")
        async with self._client.pipeline(transaction=True) as pipe:
            pipe.incrby(self._key(key), amount)
            pipe.expire(self._key(key), ttl_s, nx=True)  # set once, when the key is new
            total, _ = await pipe.execute()
        return int(total)

    async def close(self) -> None:
        await self._client.aclose()


def redis_cache(settings: Settings) -> RedisCacheStore:
    """Entry point for MEMORY_CACHE_URL."""
    url = settings.stores.memory_cache_url
    if url is None:
        raise ValueError("the Redis cache needs MEMORY_CACHE_URL")
    client = Redis.from_url(url.get_secret_value(), decode_responses=False)
    return RedisCacheStore(client, settings.cache.key_prefix)


__all__ = ["RedisCacheStore", "redis_cache"]
