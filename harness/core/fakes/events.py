"""In-memory EventStore."""

import asyncio
from collections.abc import Sequence
from uuid import uuid4

from harness.core.errors import ConcurrencyConflictError
from harness.core.event import Event, EventDraft


class InMemoryEventStore:
    def __init__(self) -> None:
        self._streams: dict[str, list[Event]] = {}
        self._lock = asyncio.Lock()

    async def append(
        self,
        stream_id: str,
        drafts: Sequence[EventDraft],
        expected_last_seq: int | None = None,
    ) -> Sequence[Event]:
        if not stream_id:
            raise ValueError("stream_id must not be empty")
        async with self._lock:
            stream = self._streams.get(stream_id, [])
            last = len(stream) - 1  # -1 == NEW_STREAM
            if expected_last_seq is not None and expected_last_seq != last:
                raise ConcurrencyConflictError(
                    f"stream {stream_id!r} is at seq {last}, expected {expected_last_seq}"
                )
            new = tuple(
                Event.model_validate(
                    draft.model_dump()
                    | {"id": uuid4(), "stream_id": stream_id, "seq": last + i + 1}
                )
                for i, draft in enumerate(drafts)
            )
            if new:
                self._streams[stream_id] = [*stream, *new]
            return new

    async def read(
        self, stream_id: str, from_seq: int = 0, to_seq: int | None = None
    ) -> Sequence[Event]:
        if from_seq < 0:
            raise ValueError("from_seq must not be negative")
        stream = self._streams.get(stream_id, [])
        end = len(stream) if to_seq is None else to_seq + 1
        return tuple(stream[from_seq:end])
