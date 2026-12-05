"""FindingStore on Postgres: one row per fingerprint, the whole finding in ``body``, the
columns the inbox filters and ranks by alongside. Ranking happens in SQL with the same
order as ``harness.core.rank_key``, so a page is one query whatever the inbox size."""

from datetime import datetime
from typing import Any
from uuid import UUID

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from pydantic import PositiveFloat

from harness.core import (
    Disposition,
    Finding,
    FindingCategory,
    FindingPage,
    FindingQuery,
    NotFoundError,
    Validation,
    Verdict,
)

_COLUMNS = (
    "id, fingerprint, kind, category, domain, status, verdict, impact_amount, confidence, "
    "detected_at, body"
)
_WHERE = (
    "(%(category)s::text IS NULL OR category = %(category)s) "
    "AND (%(kind)s::text IS NULL OR kind = %(kind)s) "
    "AND (%(domains)s::text[] IS NULL OR domain = ANY(%(domains)s)) "
    "AND (%(statuses)s::text[] IS NULL OR status = ANY(%(statuses)s)) "
    "AND (NOT %(no_verdict)s OR verdict IS NULL) "
    "AND (%(no_verdict)s OR %(verdict)s::text IS NULL OR verdict = %(verdict)s) "
    "AND (%(min_impact)s::numeric IS NULL "
    "     OR (impact_amount IS NOT NULL AND abs(impact_amount) >= %(min_impact)s))"
)
# harness.core.rank_key, in SQL: money first, then |impact| x confidence x freshness,
# mistakes before growth, newer first, then id
_RANK = (
    "(impact_amount IS NULL), "
    "coalesce(abs(impact_amount)::float8, 1.0) * confidence "
    "  * power(0.5, greatest(0, extract(epoch FROM (%(now)s - detected_at))) / 3600.0 "
    "    / %(half_life)s) DESC, "
    f"(category <> '{FindingCategory.MISTAKE.value}'), detected_at DESC, id::text"
)


def _row(finding: Finding) -> dict[str, Any]:
    return {
        "id": finding.id,
        "fingerprint": finding.fingerprint,
        "kind": finding.kind.value,
        "category": finding.category.value,
        "domain": finding.domain,
        "status": finding.status.value,
        "verdict": finding.verdict.decision.value if finding.verdict else None,
        "impact_amount": finding.impact.amount if finding.impact else None,
        "confidence": finding.confidence,
        "detected_at": finding.detected_at,
        "body": Jsonb(finding.model_dump(mode="json")),
    }


class PostgresFindingStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def record(self, finding: Finding) -> Finding:
        async with self._pool.connection() as conn, conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (finding.fingerprint,))
            row = await (
                await conn.cursor(row_factory=dict_row).execute(
                    "SELECT body FROM findings WHERE fingerprint = %s", (finding.fingerprint,)
                )
            ).fetchone()
            if row is None:
                stored = finding.model_copy(
                    update={"first_seen_at": finding.first_seen_at or finding.detected_at}
                )
                values = _row(stored)
                await conn.execute(
                    f"INSERT INTO findings ({_COLUMNS}) VALUES (%(id)s, %(fingerprint)s, "  # noqa: S608 - constant fragments; every value is a parameter
                    "%(kind)s, %(category)s, %(domain)s, %(status)s, %(verdict)s, "
                    "%(impact_amount)s, %(confidence)s, %(detected_at)s, %(body)s)",
                    values,
                )
                return stored
            known = Finding.model_validate(row["body"])
            stored = finding.model_copy(
                update={
                    "id": known.id,
                    "first_seen_at": known.first_seen_at,
                    "times_seen": known.times_seen + 1,
                    "disposition": known.disposition,
                    "status": known.status,
                    "verdict": finding.verdict or known.verdict,
                }
            )
            await self._write(conn, stored)
            return stored

    async def get(self, finding_id: UUID) -> Finding | None:
        async with self._pool.connection() as conn:
            row = await (
                await conn.cursor(row_factory=dict_row).execute(
                    "SELECT body FROM findings WHERE id = %s", (finding_id,)
                )
            ).fetchone()
        return None if row is None else Finding.model_validate(row["body"])

    async def page(
        self, query: FindingQuery, *, now: datetime, half_life_h: PositiveFloat
    ) -> FindingPage:
        params: dict[str, Any] = {
            "category": query.category.value if query.category else None,
            "kind": query.kind.value if query.kind else None,
            "domains": sorted(query.domains) if query.domains is not None else None,
            "statuses": sorted(s.value for s in query.statuses)
            if query.statuses is not None
            else None,
            "no_verdict": query.no_verdict,
            "verdict": query.verdict.value if query.verdict else None,
            "min_impact": query.min_impact,
            "now": now,
            "half_life": float(half_life_h),
            "limit": query.limit,
            "offset": query.offset,
        }
        async with self._pool.connection() as conn:
            cursor = conn.cursor(row_factory=dict_row)
            total_row = await (
                await cursor.execute(
                    f"SELECT count(*) AS n FROM findings WHERE {_WHERE}",  # noqa: S608 - constant fragments; every value is a parameter
                    params,
                )
            ).fetchone()
            rows = await (
                await cursor.execute(
                    f"SELECT body FROM findings WHERE {_WHERE} ORDER BY {_RANK} "  # noqa: S608 - constant fragments; every value is a parameter
                    "LIMIT %(limit)s OFFSET %(offset)s",
                    params,
                )
            ).fetchall()
        total = int(total_row["n"]) if total_row else 0
        return FindingPage(
            total=total, items=tuple(Finding.model_validate(r["body"]) for r in rows)
        )

    async def set_disposition(self, finding_id: UUID, disposition: Disposition) -> Finding:
        return await self._update(finding_id, disposition=disposition, status=disposition.status)

    async def set_verdict(self, finding_id: UUID, verdict: Verdict) -> Finding:
        return await self._update(finding_id, verdict=verdict)

    async def set_validation(self, finding_id: UUID, validation: Validation) -> Finding:
        return await self._update(finding_id, validation=validation)

    async def _update(self, finding_id: UUID, **changes: object) -> Finding:
        async with self._pool.connection() as conn, conn.transaction():
            row = await (
                await conn.cursor(row_factory=dict_row).execute(
                    "SELECT body FROM findings WHERE id = %s FOR UPDATE", (finding_id,)
                )
            ).fetchone()
            if row is None:
                raise NotFoundError(f"no finding {finding_id}")
            known = Finding.model_validate(row["body"])
            updated = Finding.model_validate({**known.model_dump(), **changes})
            await self._write(conn, updated)
            return updated

    @staticmethod
    async def _write(conn: Any, finding: Finding) -> None:
        values = _row(finding)
        await conn.execute(
            "UPDATE findings SET kind = %(kind)s, category = %(category)s, domain = %(domain)s, "
            "status = %(status)s, verdict = %(verdict)s, impact_amount = %(impact_amount)s, "
            "confidence = %(confidence)s, detected_at = %(detected_at)s, body = %(body)s, "
            "updated_at = now() WHERE id = %(id)s",
            values,
        )
