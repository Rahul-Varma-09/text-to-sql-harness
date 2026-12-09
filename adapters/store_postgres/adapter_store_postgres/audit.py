"""AuditLog on Postgres: one append-only table (a trigger refuses updates and deletes)."""

from collections.abc import Collection, Mapping, Sequence

from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from harness.core import AuditEntry, ConflictError


class PostgresAuditLog:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def record(self, entry: AuditEntry) -> None:
        try:
            async with self._pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO audit_log (entry_id, at, actor, action, subject, details, note) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (
                        entry.entry_id,
                        entry.at,
                        entry.actor,
                        entry.action,
                        entry.subject,
                        Jsonb(entry.details),
                        entry.note,
                    ),
                )
        except errors.UniqueViolation as exc:
            raise ConflictError(f"audit entry {entry.entry_id!r} already exists") from exc

    async def entries(
        self,
        *,
        subject: str | None = None,
        action_prefix: str | None = None,
        limit: int = 100,
    ) -> Sequence[AuditEntry]:
        async with self._pool.connection() as conn:
            rows = await (
                await conn.cursor(row_factory=dict_row).execute(
                    "SELECT entry_id, at, actor, action, subject, details, note FROM audit_log "
                    "WHERE (%(subject)s::text IS NULL OR subject = %(subject)s) "
                    "AND (%(prefix)s::text IS NULL OR starts_with(action, %(prefix)s)) "
                    "ORDER BY at DESC, seq DESC LIMIT %(limit)s",
                    {"subject": subject, "prefix": action_prefix, "limit": limit},
                )
            ).fetchall()
        return tuple(AuditEntry.model_validate(row) for row in rows)

    async def latest(
        self, subjects: Collection[str], *, action_prefix: str | None = None
    ) -> Mapping[str, AuditEntry]:
        wanted = sorted(set(subjects))
        if not wanted:
            return {}
        async with self._pool.connection() as conn:
            rows = await (
                await conn.cursor(row_factory=dict_row).execute(
                    "SELECT DISTINCT ON (subject) entry_id, at, actor, action, subject, details, "
                    "note FROM audit_log WHERE subject = ANY(%(subjects)s) "
                    "AND (%(prefix)s::text IS NULL OR starts_with(action, %(prefix)s)) "
                    "ORDER BY subject, at DESC, seq DESC",
                    {"subjects": wanted, "prefix": action_prefix},
                )
            ).fetchall()
        return {row["subject"]: AuditEntry.model_validate(row) for row in rows}
