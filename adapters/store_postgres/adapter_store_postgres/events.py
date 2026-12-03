"""EventStore on Postgres: one append-only table, streams kept apart by ``stream_id``.

An append takes a transaction-scoped advisory lock on its stream, reads the stream's last
``seq``, checks ``expected_last_seq`` and inserts the drafts after it, so concurrent appends
to one stream serialise and ``seq`` stays gap-free; other streams don't wait. The primary key
``(stream_id, seq)`` backs this up."""

from collections.abc import Sequence
from uuid import uuid4

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from harness.core import ConcurrencyConflictError, Event, EventDraft


class PostgresEventStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def append(
        self,
        stream_id: str,
        drafts: Sequence[EventDraft],
        expected_last_seq: int | None = None,
    ) -> Sequence[Event]:
        if not stream_id:
            raise ValueError("stream_id must not be empty")
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (stream_id,))
            row = await (
                await conn.execute(
                    "SELECT coalesce(max(seq), -1) FROM events WHERE stream_id = %s", (stream_id,)
                )
            ).fetchone()
            last = int(row[0]) if row is not None else -1
            if expected_last_seq is not None and expected_last_seq != last:
                raise ConcurrencyConflictError(
                    f"stream {stream_id!r} is at seq {last}, expected {expected_last_seq}"
                )
            events = tuple(
                Event.model_validate(
                    draft.model_dump()
                    | {"id": uuid4(), "stream_id": stream_id, "seq": last + i + 1}
                )
                for i, draft in enumerate(drafts)
            )
            if events:
                async with conn.cursor() as cursor:
                    await cursor.executemany(
                        "INSERT INTO events (stream_id, seq, id, type, actor_id, occurred_at, "
                        "payload, trace_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                        [
                            (
                                e.stream_id,
                                e.seq,
                                e.id,
                                e.type,
                                e.actor_id,
                                e.occurred_at,
                                Jsonb(e.payload),
                                e.trace_id,
                            )
                            for e in events
                        ],
                    )
            return events

    async def read(
        self, stream_id: str, from_seq: int = 0, to_seq: int | None = None
    ) -> Sequence[Event]:
        if from_seq < 0:
            raise ValueError("from_seq must not be negative")
        async with self._pool.connection() as conn:
            rows = await (
                await conn.cursor(row_factory=dict_row).execute(
                    "SELECT stream_id, seq, id, type, actor_id, occurred_at, payload, trace_id "
                    "FROM events WHERE stream_id = %(stream)s AND seq >= %(start)s "
                    "AND (%(end)s::integer IS NULL OR seq <= %(end)s) ORDER BY seq",
                    {"stream": stream_id, "start": from_seq, "end": to_seq},
                )
            ).fetchall()
        return tuple(Event.model_validate(row) for row in rows)
