"""Contract for the EventStore port."""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import JsonValue

from harness.core import NEW_STREAM, ConcurrencyConflictError, EventDraft, EventStore

WHEN = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def draft(event_type: str = "question.asked", **payload: JsonValue) -> EventDraft:
    return EventDraft(type=event_type, actor_id="u-1", occurred_at=WHEN, payload=payload)


class EventStoreContract:
    @pytest.fixture
    def store(self) -> EventStore:
        raise NotImplementedError("override the `store` fixture")

    @pytest.fixture
    def stream(self) -> str:
        """A fresh stream id, so suites can share one real database."""
        return f"contract-{uuid4()}"

    def test_satisfies_the_port(self, store: EventStore) -> None:
        assert isinstance(store, EventStore)

    async def test_unknown_stream_reads_empty(self, store: EventStore, stream: str) -> None:
        assert list(await store.read(stream)) == []

    async def test_append_assigns_consecutive_seq_from_zero(
        self, store: EventStore, stream: str
    ) -> None:
        first = await store.append(stream, [draft(n=1), draft(n=2)])
        second = await store.append(stream, [draft(n=3)])
        assert [e.seq for e in [*first, *second]] == [0, 1, 2]
        assert all(e.stream_id == stream for e in [*first, *second])

    async def test_stored_events_keep_draft_fields(self, store: EventStore, stream: str) -> None:
        source = draft("ir.resolved", ir={"metrics": ["orders.revenue"]}, n=[1, 2.5, None])
        (event,) = await store.append(stream, [source])
        assert event.model_dump(include=set(EventDraft.model_fields)) == source.model_dump()
        assert list(await store.read(stream)) == [event]

    async def test_event_ids_are_unique(self, store: EventStore, stream: str) -> None:
        events = await store.append(stream, [draft(), draft(), draft()])
        assert len({e.id for e in events}) == 3

    async def test_read_range_is_inclusive_and_ordered(
        self, store: EventStore, stream: str
    ) -> None:
        await store.append(stream, [draft(n=i) for i in range(5)])
        assert [e.seq for e in await store.read(stream, from_seq=1, to_seq=3)] == [1, 2, 3]
        assert [e.seq for e in await store.read(stream, from_seq=3)] == [3, 4]
        assert [e.seq for e in await store.read(stream, to_seq=0)] == [0]

    async def test_streams_are_independent(self, store: EventStore, stream: str) -> None:
        other = f"{stream}-other"
        await store.append(stream, [draft()])
        (event,) = await store.append(other, [draft()])
        assert event.seq == 0
        assert len(await store.read(stream)) == 1

    async def test_expected_seq_matches(self, store: EventStore, stream: str) -> None:
        await store.append(stream, [draft()], expected_last_seq=NEW_STREAM)
        (event,) = await store.append(stream, [draft()], expected_last_seq=0)
        assert event.seq == 1

    @pytest.mark.parametrize("expected", [NEW_STREAM, 1, 5])
    async def test_stale_expected_seq_conflicts_and_writes_nothing(
        self, store: EventStore, stream: str, expected: int
    ) -> None:
        await store.append(stream, [draft()])
        with pytest.raises(ConcurrencyConflictError):
            await store.append(stream, [draft()], expected_last_seq=expected)
        assert len(await store.read(stream)) == 1

    async def test_expecting_existing_seq_on_new_stream_conflicts(
        self, store: EventStore, stream: str
    ) -> None:
        with pytest.raises(ConcurrencyConflictError):
            await store.append(stream, [draft()], expected_last_seq=0)

    async def test_concurrent_writers_with_same_expectation_one_wins(
        self, store: EventStore, stream: str
    ) -> None:
        await store.append(stream, [draft()])
        results = await asyncio.gather(
            *(store.append(stream, [draft(n=i)], expected_last_seq=0) for i in range(4)),
            return_exceptions=True,
        )
        assert sum(not isinstance(r, BaseException) for r in results) == 1
        assert all(
            isinstance(r, ConcurrencyConflictError) for r in results if isinstance(r, BaseException)
        )
        assert [e.seq for e in await store.read(stream)] == [0, 1]

    async def test_empty_append_is_a_no_op(self, store: EventStore, stream: str) -> None:
        assert list(await store.append(stream, [])) == []
        assert list(await store.read(stream)) == []
