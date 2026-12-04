"""EventNotifier on Postgres: LISTEN on the channel the ``events`` trigger notifies
(migration 0006). Each listener holds its own connection (LISTEN needs one outside the pool)
for as long as it listens; a background reader moves notices into the listener's queue."""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import psycopg

from harness.core import ChangeStream, StreamChange

CHANNEL = "t2s_events"


class PostgresEventNotifier:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    @asynccontextmanager
    async def listen(self, prefix: str) -> AsyncIterator[AsyncIterator[StreamChange]]:
        conn = await psycopg.AsyncConnection.connect(self._dsn, autocommit=True)
        stream = ChangeStream()

        async def read() -> None:
            try:
                async for notice in conn.notifies():
                    stream_id, _, seq = notice.payload.rpartition(" ")
                    if stream_id.startswith(prefix):
                        stream.put(StreamChange(stream_id=stream_id, seq=int(seq)))
            except psycopg.Error as exc:
                stream.fail(exc)  # the listener sees it and listens again
            else:
                stream.fail(ConnectionError("the notification connection closed"))

        try:
            await conn.execute(f"LISTEN {CHANNEL}")
            reader = asyncio.create_task(read(), name=f"listen-{CHANNEL}")
            try:
                yield stream
            finally:
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await reader
        finally:
            await conn.close()
