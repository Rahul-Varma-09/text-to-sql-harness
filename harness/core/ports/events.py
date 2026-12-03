"""EventStore port: the append-only log behind memory (P3.9) and the task board (P6.9)."""

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from harness.core.event import Event, EventDraft

NEW_STREAM = -1
"""``expected_last_seq`` value meaning "the stream must not exist yet"."""


@runtime_checkable
class EventStore(Protocol):
    async def append(
        self,
        stream_id: str,
        drafts: Sequence[EventDraft],
        expected_last_seq: int | None = None,
    ) -> Sequence[Event]:
        """Append atomically and return the stored events with consecutive ``seq``.

        With ``expected_last_seq`` set, raise ``ConcurrencyConflictError`` unless the
        stream's last ``seq`` equals it (``NEW_STREAM`` for an empty stream).
        """
        ...

    async def read(
        self, stream_id: str, from_seq: int = 0, to_seq: int | None = None
    ) -> Sequence[Event]:
        """Events with ``from_seq <= seq <= to_seq`` in order; empty for unknown streams."""
        ...
