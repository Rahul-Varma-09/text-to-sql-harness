"""Contract for the EventNotifier port (P6.9): word of appended events reaches listeners.

An implementation provides the ``notifier`` and the ``store`` whose appends it announces."""

import asyncio
from collections.abc import AsyncIterator
from uuid import uuid4

import pytest

from harness.core import EventNotifier, EventStore, StreamChange
from testkit.contracts.events import draft

ARRIVE_S = 5.0
"""How long a test waits for a change that should come."""
QUIET_S = 0.2
"""How long a test waits to be sure a change doesn't come."""


async def next_change(changes: AsyncIterator[StreamChange]) -> StreamChange:
    return await asyncio.wait_for(anext(changes), ARRIVE_S)


async def nothing_more(changes: AsyncIterator[StreamChange]) -> bool:
    try:
        await asyncio.wait_for(anext(changes), QUIET_S)
    except TimeoutError:
        return True
    return False


class EventNotifierContract:
    @pytest.fixture
    def notifier(self) -> EventNotifier:
        raise NotImplementedError("override the `notifier` fixture")

    @pytest.fixture
    def store(self) -> EventStore:
        raise NotImplementedError("override the `store` fixture")

    @pytest.fixture
    def prefix(self) -> str:
        """A fresh stream prefix, so suites can share one real database."""
        return f"contract-{uuid4().hex[:8]}:"

    def test_satisfies_the_port(self, notifier: EventNotifier) -> None:
        assert isinstance(notifier, EventNotifier)

    async def test_each_appended_event_is_announced_in_order(
        self, notifier: EventNotifier, store: EventStore, prefix: str
    ) -> None:
        stream = f"{prefix}a"
        async with notifier.listen(prefix) as changes:
            await store.append(stream, [draft(n=1), draft(n=2)])
            await store.append(stream, [draft(n=3)])
            got = [await next_change(changes) for _ in range(3)]
            assert got == [StreamChange(stream_id=stream, seq=s) for s in (0, 1, 2)]
            assert await nothing_more(changes)

    async def test_only_streams_with_the_prefix(
        self, notifier: EventNotifier, store: EventStore, prefix: str
    ) -> None:
        async with notifier.listen(f"{prefix}task:") as changes:
            await store.append(f"{prefix}session:1", [draft()])
            await store.append(f"{prefix}task:1", [draft()])
            assert (await next_change(changes)).stream_id == f"{prefix}task:1"
            assert await nothing_more(changes)

    async def test_every_listener_hears(
        self, notifier: EventNotifier, store: EventStore, prefix: str
    ) -> None:
        async with notifier.listen(prefix) as first, notifier.listen(prefix) as second:
            await store.append(f"{prefix}x", [draft()])
            assert (await next_change(first)).seq == 0
            assert (await next_change(second)).seq == 0

    async def test_earlier_appends_are_not_replayed(
        self, notifier: EventNotifier, store: EventStore, prefix: str
    ) -> None:
        await store.append(f"{prefix}old", [draft()])
        async with notifier.listen(prefix) as changes:
            assert await nothing_more(changes)
            await store.append(f"{prefix}new", [draft()])
            assert (await next_change(changes)).stream_id == f"{prefix}new"
