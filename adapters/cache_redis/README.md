# t2s-adapter-cache-redis

The `CacheStore` port on Redis (P3.10), used when `MEMORY_CACHE_URL` is set (the `t2s.caches`
entry point `redis`), so every API worker shares the semantic and result caches. Without it the
app uses the in-memory store, which each process keeps for itself.

- Keys live under `CACHE_KEY_PREFIX` (`t2s:cache:` by default), so the cache can share a server
  or database with Celery.
- `set` stores with an expiry (`EX`); Redis drops expired entries itself.
- `delete_prefix` walks the keys with `SCAN` and removes them with `UNLINK` in batches, never
  `KEYS`, so invalidating a namespace doesn't block the server.

T3: `tests/integration/cache_redis` runs the `CacheStore` contract against the stack's Redis.
