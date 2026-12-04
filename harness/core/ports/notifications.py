"""EventNotifier port (P6.9): word that a stream changed, pushed to whoever listens.

The event store stays the truth; a notification only says "stream S has an event at seq N",
so a listener reads what it missed from the store. Listening starts with the changes made
after ``listen`` is entered: a projection enters first, then rebuilds, then follows, and
misses nothing. Postgres delivers them with LISTEN/NOTIFY from a trigger on ``events``, so
appends from every process are seen; in memory, the event store notifies its own listeners.
"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from typing import Protocol, runtime_checkable

from pydantic import NonNegativeInt

from harness.core._base import CoreModel, NonEmptyStr


class StreamChange(CoreModel):
    stream_id: NonEmptyStr
    seq: NonNegativeInt
    """The position of the new event (one change per event appended)."""


@runtime_checkable
class EventNotifier(Protocol):
    def listen(self, prefix: str) -> AbstractAsyncContextManager[AsyncIterator[StreamChange]]:
        """Changes to streams whose id starts with ``prefix``, in the order they were
        committed, from now until the context exits."""
        ...


class ChangeStream:
    """Changes read from a queue: an async iterator that a cancelled wait (a timeout) leaves
    usable, unlike an async generator, which a cancellation closes for good. ``fail`` ends
    it with an error (the connection behind it was lost), so a listener notices."""

    def __init__(self) -> None:
        self._queue: asyncio.Queue[StreamChange | BaseException] = asyncio.Queue()

    def put(self, change: StreamChange) -> None:
        self._queue.put_nowait(change)

    def fail(self, error: BaseException) -> None:
        self._queue.put_nowait(error)

    def __aiter__(self) -> ChangeStream:
        return self

    async def __anext__(self) -> StreamChange:
        item = await self._queue.get()
        if isinstance(item, BaseException):
            self._queue.put_nowait(item)  # stays failed
            raise item
        return item
