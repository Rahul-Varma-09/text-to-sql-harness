"""SkillStore on Postgres: one row per version, the whole record as JSON, the status and the
one-active rule as columns and a partial unique index."""

from collections.abc import Sequence
from typing import Any

from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from harness.core import ConcurrencyConflictError, ConflictError, SkillStatus, SkillVersion

_INSERT = (
    "INSERT INTO skill_versions (name, version, content_hash, status, registered_at, record) "
    "VALUES (%s, %s, %s, %s, %s, %s)"
)
_GET = "SELECT record FROM skill_versions WHERE name = %s AND version = %s"
_VERSIONS = "SELECT record FROM skill_versions WHERE name = %s ORDER BY registered_at, version"
_NAMES = "SELECT DISTINCT name FROM skill_versions ORDER BY name"
_LOCK = "SELECT status FROM skill_versions WHERE name = %s AND version = %s FOR UPDATE"
_UPDATE = (
    "UPDATE skill_versions SET status = %s, content_hash = %s, record = %s "
    "WHERE name = %s AND version = %s"
)


def _json(version: SkillVersion) -> Jsonb:
    return Jsonb(version.model_dump(mode="json"))


class PostgresSkillStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def add(self, version: SkillVersion) -> None:
        try:
            async with self._pool.connection() as conn:
                await conn.execute(
                    _INSERT,
                    (
                        version.name,
                        version.version,
                        version.content_hash,
                        version.status.value,
                        version.registered_at,
                        _json(version),
                    ),
                )
        except errors.UniqueViolation as exc:
            raise ConflictError(f"{version.ref} is already registered, or a second active") from exc

    async def _records(self, sql: str, params: tuple[Any, ...]) -> list[SkillVersion]:
        async with self._pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(sql, params)
            return [SkillVersion.model_validate(r["record"]) for r in await cur.fetchall()]

    async def get(self, name: str, version: str) -> SkillVersion | None:
        found = await self._records(_GET, (name, version))
        return found[0] if found else None

    async def versions(self, name: str) -> list[SkillVersion]:
        return await self._records(_VERSIONS, (name,))

    async def names(self) -> list[str]:
        async with self._pool.connection() as conn, conn.cursor() as cur:
            await cur.execute(_NAMES)
            return [r[0] for r in await cur.fetchall()]

    async def apply(self, changes: Sequence[tuple[SkillVersion, SkillStatus]]) -> None:
        # leave active last, so the one-active index never sees two at once
        ordered = sorted(changes, key=lambda c: c[0].status is SkillStatus.ACTIVE)
        try:
            async with self._pool.connection() as conn, conn.transaction():
                for record, expected in ordered:
                    cur = await conn.execute(_LOCK, (record.name, record.version))
                    row = await cur.fetchone()
                    if row is None or row[0] != expected.value:
                        found = row[0] if row else "missing"
                        raise ConcurrencyConflictError(
                            f"{record.ref} is {found}, not {expected.value}: it changed meanwhile"
                        )
                for record, _ in ordered:
                    await conn.execute(
                        _UPDATE,
                        (
                            record.status.value,
                            record.content_hash,
                            _json(record),
                            record.name,
                            record.version,
                        ),
                    )
        except errors.UniqueViolation as exc:
            raise ConflictError("more than one active version of a skill") from exc
