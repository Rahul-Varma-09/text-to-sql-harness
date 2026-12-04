"""Contract for the CacheStore port. ``age`` makes time pass for the store: a fake clock moves
forward, a real store waits."""

from collections.abc import Awaitable, Callable
from uuid import uuid4

import pytest

from harness.core import CacheStore

Age = Callable[[float], Awaitable[None]]


class CacheStoreContract:
    @pytest.fixture
    def cache(self) -> CacheStore:
        raise NotImplementedError("override the `cache` fixture")

    @pytest.fixture
    def age(self) -> Age:
        raise NotImplementedError("override the `age` fixture")

    @pytest.fixture
    def ns(self) -> str:
        """A fresh key prefix, so suites can share one real store."""
        return f"contract:{uuid4().hex[:10]}:"

    def test_satisfies_the_port(self, cache: CacheStore) -> None:
        assert isinstance(cache, CacheStore)

    async def test_a_missing_key_is_none(self, cache: CacheStore, ns: str) -> None:
        assert await cache.get(f"{ns}nothing") is None

    async def test_values_come_back_byte_for_byte(self, cache: CacheStore, ns: str) -> None:
        value = b'\x00\xff{"rows": 3}\xe2\x82\xb9'
        await cache.set(f"{ns}k", value, 60)
        assert await cache.get(f"{ns}k") == value

    async def test_set_replaces(self, cache: CacheStore, ns: str) -> None:
        await cache.set(f"{ns}k", b"old", 60)
        await cache.set(f"{ns}k", b"new", 60)
        assert await cache.get(f"{ns}k") == b"new"

    async def test_delete(self, cache: CacheStore, ns: str) -> None:
        await cache.set(f"{ns}a", b"1", 60)
        await cache.set(f"{ns}b", b"2", 60)
        await cache.delete([f"{ns}a", f"{ns}missing"])
        assert (await cache.get(f"{ns}a"), await cache.get(f"{ns}b")) == (None, b"2")

    async def test_delete_prefix_removes_only_that_prefix(self, cache: CacheStore, ns: str) -> None:
        for key in ("result:dw:1", "result:dw:2", "result:other:1", "semantic:1"):
            await cache.set(f"{ns}{key}", b"x", 60)
        assert await cache.delete_prefix(f"{ns}result:dw:") == 2
        assert await cache.get(f"{ns}result:dw:1") is None
        assert await cache.get(f"{ns}result:other:1") == b"x"
        assert await cache.get(f"{ns}semantic:1") == b"x"
        assert await cache.delete_prefix(f"{ns}nothing:") == 0

    async def test_entries_expire(self, cache: CacheStore, ns: str, age: Age) -> None:
        await cache.set(f"{ns}short", b"x", 1)
        await cache.set(f"{ns}long", b"y", 60)
        await age(1.2)
        assert await cache.get(f"{ns}short") is None
        assert await cache.get(f"{ns}long") == b"y"

    async def test_incr_counts_from_zero_and_adds(self, cache: CacheStore, ns: str) -> None:
        assert await cache.incr(f"{ns}n", 5, 60) == 5
        assert await cache.incr(f"{ns}n", 3, 60) == 8
        assert await cache.incr(f"{ns}n", -2, 60) == 6
        assert await cache.get(f"{ns}n") == b"6"

    async def test_incr_keeps_the_first_expiry(self, cache: CacheStore, ns: str, age: Age) -> None:
        await cache.incr(f"{ns}spent", 1, 1)
        await cache.incr(f"{ns}spent", 1, 60)  # doesn't extend the first second
        await age(1.2)
        assert await cache.get(f"{ns}spent") is None
        assert await cache.incr(f"{ns}spent", 4, 60) == 4  # starts again
