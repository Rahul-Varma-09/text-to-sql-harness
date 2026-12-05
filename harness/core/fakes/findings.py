"""In-memory FindingStore."""

import asyncio
from datetime import datetime
from uuid import UUID

from pydantic import PositiveFloat

from harness.core.errors import NotFoundError
from harness.core.finding import Disposition, Finding, Validation, Verdict, rank_key
from harness.core.ports.findings import FindingPage, FindingQuery


def matches(finding: Finding, query: FindingQuery) -> bool:
    if query.category is not None and finding.category is not query.category:
        return False
    if query.kind is not None and finding.kind is not query.kind:
        return False
    if query.domains is not None and finding.domain not in query.domains:
        return False
    if query.statuses is not None and finding.status not in query.statuses:
        return False
    if query.no_verdict:
        if finding.verdict is not None:
            return False
    elif query.verdict is not None and (
        finding.verdict is None or finding.verdict.decision is not query.verdict
    ):
        return False
    return query.min_impact is None or (
        finding.impact is not None and abs(finding.impact.amount) >= query.min_impact
    )


class InMemoryFindingStore:
    def __init__(self) -> None:
        self._findings: dict[UUID, Finding] = {}
        self._by_fingerprint: dict[str, UUID] = {}
        self._lock = asyncio.Lock()

    async def record(self, finding: Finding) -> Finding:
        async with self._lock:
            known_id = self._by_fingerprint.get(finding.fingerprint)
            if known_id is None:
                stored = finding.model_copy(
                    update={"first_seen_at": finding.first_seen_at or finding.detected_at}
                )
                self._by_fingerprint[finding.fingerprint] = stored.id
            else:
                known = self._findings[known_id]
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
            self._findings[stored.id] = stored
            return stored

    async def get(self, finding_id: UUID) -> Finding | None:
        return self._findings.get(finding_id)

    async def page(
        self, query: FindingQuery, *, now: datetime, half_life_h: PositiveFloat
    ) -> FindingPage:
        found = [f for f in self._findings.values() if matches(f, query)]
        found.sort(key=lambda f: rank_key(f, now, half_life_h))
        window = found[query.offset : query.offset + query.limit]
        return FindingPage(total=len(found), items=tuple(window))

    async def set_disposition(self, finding_id: UUID, disposition: Disposition) -> Finding:
        return self._update(finding_id, disposition=disposition, status=disposition.status)

    async def set_verdict(self, finding_id: UUID, verdict: Verdict) -> Finding:
        return self._update(finding_id, verdict=verdict)

    async def set_validation(self, finding_id: UUID, validation: Validation) -> Finding:
        return self._update(finding_id, validation=validation)

    def _update(self, finding_id: UUID, **changes: object) -> Finding:
        known = self._findings.get(finding_id)
        if known is None:
            raise NotFoundError(f"no finding {finding_id}")
        updated = Finding.model_validate({**known.model_dump(), **changes})
        self._findings[finding_id] = updated
        return updated
