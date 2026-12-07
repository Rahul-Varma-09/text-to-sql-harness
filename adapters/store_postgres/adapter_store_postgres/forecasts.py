"""ForecastStore on Postgres: one row per published run, the run's document as JSON."""

from typing import Any

from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from harness.core import ConflictError, ForecastSummary, StoredForecast

_LATEST = (
    "SELECT run_id, spec_id, version, published_at, document FROM forecasts "
    "WHERE spec_id = %s ORDER BY published_at DESC, run_id::text DESC LIMIT 1"
)
_SUMMARIES = (
    "SELECT DISTINCT ON (spec_id) run_id, spec_id, version, published_at FROM forecasts "
    "ORDER BY spec_id, published_at DESC, run_id::text DESC"
)
_HISTORY = (
    "SELECT run_id, spec_id, version, published_at FROM forecasts WHERE spec_id = %s "
    "ORDER BY published_at DESC, run_id::text DESC LIMIT %s"
)


class PostgresForecastStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def save(self, forecast: StoredForecast) -> None:
        try:
            async with self._pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO forecasts (run_id, spec_id, version, published_at, document) "
                    "VALUES (%s, %s, %s, %s, %s)",
                    (
                        forecast.run_id,
                        forecast.spec_id,
                        forecast.version,
                        forecast.published_at,
                        Jsonb(forecast.document),
                    ),
                )
        except errors.UniqueViolation as exc:
            raise ConflictError(f"forecast run {forecast.run_id} is already stored") from exc

    async def _rows(self, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, params)
            return await cur.fetchall()

    async def latest(self, spec_id: str) -> StoredForecast | None:
        rows = await self._rows(_LATEST, (spec_id,))
        return StoredForecast.model_validate(rows[0]) if rows else None

    async def summaries(self) -> list[ForecastSummary]:
        rows = await self._rows(_SUMMARIES, ())
        return [ForecastSummary.model_validate(r) for r in rows]

    async def history(self, spec_id: str, *, limit: int) -> list[ForecastSummary]:
        rows = await self._rows(_HISTORY, (spec_id, limit))
        return [ForecastSummary.model_validate(r) for r in rows]
