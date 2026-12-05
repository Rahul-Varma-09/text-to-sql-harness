"""The insights service (P7.1): findings in, the ranked inbox out, and people's calls on
them. Detectors (P7.2-P7.5) ``record`` what they find; the inbox (P7.11) lists ``inbox``;
accepting and dismissing are the labels the agreement eval compares Laya's verdicts with.

One currency: every impact is in INSIGHTS_CURRENCY, so amounts compare and the ranking means
something; a finding in another currency is refused rather than ranked wrongly.
"""

from uuid import UUID, uuid4

from pydantic import JsonValue, PositiveFloat

from harness.core import (
    AuditEntry,
    AuditLog,
    Clock,
    Disposition,
    Finding,
    FindingPage,
    FindingQuery,
    FindingStatus,
    FindingStore,
    NotFoundError,
    Principal,
    Validation,
    Verdict,
)

AUDIT_ACTION = "insights.finding"


class InsightsService:
    def __init__(
        self,
        store: FindingStore,
        audit: AuditLog,
        clock: Clock,
        *,
        currency: str,
        half_life_h: PositiveFloat,
    ) -> None:
        self._store = store
        self._audit = audit
        self._clock = clock
        self._currency = currency
        self._half_life_h = half_life_h

    @property
    def half_life_h(self) -> float:
        return self._half_life_h

    async def record(self, finding: Finding) -> Finding:
        """Store what a detector found (or update it, when it was found before)."""
        if finding.impact is not None and finding.impact.currency != self._currency:
            raise ValueError(
                f"impact is in {finding.impact.currency}; findings are kept in {self._currency}"
            )
        stored = await self._store.record(finding)
        step = "detected" if stored.times_seen == 1 else "seen_again"
        details: dict[str, JsonValue] = {
            "kind": stored.kind.value,
            "domain": stored.domain,
            "times_seen": stored.times_seen,
            "confidence": stored.confidence,
        }
        if stored.impact is not None:
            details["impact"] = str(stored.impact.amount)
        await self._record(step, f"detector:{stored.detector}", stored.id, details)
        return stored

    async def inbox(self, query: FindingQuery) -> FindingPage:
        """Findings ranked by what is at stake now (``harness.core.rank_key``)."""
        return await self._store.page(query, now=self._clock.now(), half_life_h=self._half_life_h)

    async def get(self, finding_id: UUID) -> Finding:
        found = await self._store.get(finding_id)
        if found is None:
            raise NotFoundError(f"no finding {finding_id}")
        return found

    async def record_validation(self, finding_id: UUID, validation: Validation) -> Finding:
        """Keep the evidence's latest independent re-run (P7.6) on the finding."""
        updated = await self._store.set_validation(finding_id, validation)
        details: dict[str, JsonValue] = {
            "status": validation.status,
            "checks": [
                {"status": c.status, "observed": c.observed, "recomputed": c.recomputed}
                for c in validation.checks
            ],
        }
        await self._record("validated", "insights:evidence", finding_id, details)
        return updated

    async def record_verdict(
        self,
        finding_id: UUID,
        verdict: Verdict,
        *,
        facts: dict[str, JsonValue],
        thresholds: dict[str, JsonValue],
    ) -> Finding:
        """Keep Laya's verdict on the finding; the audit entry holds what it was judged on."""
        updated = await self._store.set_verdict(finding_id, verdict)
        details: dict[str, JsonValue] = {
            "decision": verdict.decision.value,
            "rules": list(verdict.rule_ids),
            "version": verdict.version,
            "facts": facts,
            "thresholds": thresholds,
        }
        await self._record("judged", "laya", finding_id, details, "; ".join(verdict.reasons))
        return updated

    async def accept(self, finding_id: UUID, by: Principal, note: str = "") -> Finding:
        return await self._decide(finding_id, FindingStatus.ACCEPTED, by, note)

    async def dismiss(self, finding_id: UUID, by: Principal, note: str = "") -> Finding:
        return await self._decide(finding_id, FindingStatus.DISMISSED, by, note)

    async def _decide(
        self, finding_id: UUID, status: FindingStatus, by: Principal, note: str
    ) -> Finding:
        actor = f"{by.kind.value}:{by.subject_id}"
        disposition = Disposition(status=status, by=actor, at=self._clock.now(), note=note)
        updated = await self._store.set_disposition(finding_id, disposition)
        details: dict[str, JsonValue] = {"kind": updated.kind.value, "domain": updated.domain}
        if updated.verdict is not None:  # what Laya said, beside what the person said
            details["verdict"] = updated.verdict.decision.value
        await self._record(status.value, actor, finding_id, details, note)
        return updated

    async def _record(
        self,
        step: str,
        actor: str,
        finding_id: UUID,
        details: dict[str, JsonValue],
        note: str = "",
    ) -> None:
        await self._audit.record(
            AuditEntry(
                entry_id=uuid4().hex,
                at=self._clock.now(),
                actor=actor,
                action=f"{AUDIT_ACTION}.{step}",
                subject=str(finding_id),
                details=details,
                note=note,
            )
        )
