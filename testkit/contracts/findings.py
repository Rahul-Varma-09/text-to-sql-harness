"""Contract for the FindingStore port (P7.1): kept by fingerprint, updated when found again,
ranked by ``rank_key``, filtered, accepted or dismissed, given a verdict."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from harness.core import (
    Disposition,
    Evidence,
    EvidenceCheck,
    Finding,
    FindingCategory,
    FindingKind,
    FindingQuery,
    FindingStatus,
    FindingStore,
    Impact,
    NotFoundError,
    QueryIR,
    Validation,
    Verdict,
    VerdictDecision,
    rank_key,
)

NOW = datetime(2026, 12, 4, 9, 0, tzinfo=UTC)
HALF_LIFE_H = 24.0
IR = QueryIR(metrics=("orders.revenue",), dimensions=("stores.city",))


def finding(
    title: str = "Discounts above policy in Pune",
    *,
    impact: float | str | None = 1000,
    confidence: float = 0.9,
    age_h: float = 0,
    kind: FindingKind = FindingKind.INVARIANT_VIOLATION,
    **changes: Any,
) -> Finding:
    category = (
        FindingCategory.GROWTH
        if kind is FindingKind.GROWTH_OPPORTUNITY
        else FindingCategory.MISTAKE
    )
    fields: dict[str, Any] = {
        "kind": kind,
        "category": category,
        "domain": "sales",
        "title": title,
        "summary": f"{title}: the summary.",
        "metrics": ("orders.discount_rate",),
        "segment": {"stores.city": "Pune"},
        "evidence": (
            Evidence(
                ir=IR,
                observed=0.12,
                expected=0.0,
                sample_size=840,
                as_of=NOW,
                result_hash="sha256:ab12",
            ),
        ),
        "impact": None
        if impact is None
        else Impact(amount=Decimal(str(impact)), currency="INR", basis="excess discount"),
        "confidence": confidence,
        "detector": "invariant_rules",
        "detector_version": "1.0.0",
        "detected_at": NOW - timedelta(hours=age_h),
        "key": title,  # a distinct finding per title unless a test says otherwise
        **changes,
    }
    return Finding(**fields)


def verdict(decision: VerdictDecision = VerdictDecision.HOLD) -> Verdict:
    return Verdict(
        decision=decision,
        rule_ids=("money_never_auto_approves",),
        reasons=("Involves money",),
        decided_at=NOW,
    )


class FindingStoreContract:
    @pytest.fixture
    def store(self) -> FindingStore:
        raise NotImplementedError("override the `store` fixture")

    async def page(self, store: FindingStore, **query: Any) -> list[str]:
        result = await store.page(FindingQuery(**query), now=NOW, half_life_h=HALF_LIFE_H)
        return [f.title for f in result.items]

    def test_satisfies_the_port(self, store: FindingStore) -> None:
        assert isinstance(store, FindingStore)

    async def test_a_new_finding_is_stored_as_first_seen(self, store: FindingStore) -> None:
        stored = await store.record(finding())
        assert stored.first_seen_at == stored.detected_at
        assert stored.times_seen == 1
        assert await store.get(stored.id) == stored
        assert await store.get(uuid4()) is None

    async def test_money_keeps_its_exact_amount(self, store: FindingStore) -> None:
        stored = await store.record(finding(impact="125000.50"))
        got = await store.get(stored.id)
        assert got is not None
        assert got.impact is not None
        assert got.impact.amount == Decimal("125000.50")

    async def test_found_again_it_is_updated_not_repeated(self, store: FindingStore) -> None:
        first = await store.record(finding(confidence=0.6, age_h=48))
        accepted = Disposition(status=FindingStatus.ACCEPTED, by="user:u-1", at=NOW)
        await store.set_disposition(first.id, accepted)
        await store.set_verdict(first.id, verdict())
        again = await store.record(finding(confidence=0.95, summary="Worse now."))
        assert again.id == first.id
        assert (again.times_seen, again.first_seen_at) == (2, first.first_seen_at)
        assert (again.confidence, again.summary, again.detected_at) == (0.95, "Worse now.", NOW)
        assert (again.status, again.disposition) == (FindingStatus.ACCEPTED, accepted)
        assert again.verdict == verdict()  # the new one had none
        newer = await store.record(finding(verdict=verdict(VerdictDecision.APPROVE)))
        assert newer.verdict is not None
        assert newer.verdict.decision is VerdictDecision.APPROVE
        assert (await store.page(FindingQuery(), now=NOW, half_life_h=HALF_LIFE_H)).total == 1
        assert await store.get(first.id) == newer

    async def test_a_different_key_segment_or_domain_is_another_finding(
        self, store: FindingStore
    ) -> None:
        await store.record(finding("same", key="2026-W47"))
        await store.record(finding("same", key="2026-W48"))
        await store.record(finding("same", key="2026-W47", segment={"stores.city": "Mumbai"}))
        await store.record(finding("same", key="2026-W47", domain="operations"))
        assert (await store.page(FindingQuery(), now=NOW, half_life_h=HALF_LIFE_H)).total == 4

    async def test_the_inbox_is_ranked_by_what_is_at_stake(self, store: FindingStore) -> None:
        cases = [
            finding("big and likely", impact=5000, confidence=0.9),  # 4500
            finding("big but unsure", impact=5000, confidence=0.5),  # 2500
            finding("small and sure", impact=1000, confidence=1.0),  # 1000
            finding("big but stale", impact=5000, confidence=0.9, age_h=72),  # 4500 / 8
            finding("no money, sure", impact=None, confidence=1.0),
            finding("no money, unsure", impact=None, confidence=0.4),
            finding(
                "no money, growth",
                impact=None,
                confidence=1.0,
                kind=FindingKind.GROWTH_OPPORTUNITY,
            ),
        ]
        for case in reversed(cases):
            await store.record(case)
        ranked = await self.page(store)
        assert ranked == [
            "big and likely",
            "big but unsure",
            "small and sure",
            "big but stale",
            "no money, sure",  # a mistake before growth at the same score
            "no money, growth",
            "no money, unsure",
        ]
        assert ranked == [
            f.title for f in sorted(cases, key=lambda f: rank_key(f, NOW, HALF_LIFE_H))
        ]

    async def test_newer_first_when_all_else_ties(self, store: FindingStore) -> None:
        older = finding("older", impact=None, confidence=1.0, age_h=0)
        newer = finding("newer", impact=None, confidence=1.0, age_h=0, detected_at=NOW)
        await store.record(older.model_copy(update={"detected_at": NOW - timedelta(seconds=1)}))
        await store.record(newer)
        # freshness differs by a hair; with a huge half-life the scores tie
        result = await store.page(FindingQuery(), now=NOW, half_life_h=1e9)
        assert [f.title for f in result.items] == ["newer", "older"]

    async def test_ranking_uses_the_given_time(self, store: FindingStore) -> None:
        # decay halves every score alike, so the time only shows against a finding that is
        # newer than ``now``: it counts as just found, never as fresher than that
        await store.record(finding("found later", impact=1000, age_h=-48))  # 900
        await store.record(finding("found now", impact=1500, age_h=0))  # 1350
        assert await self.page(store) == ["found now", "found later"]
        later = await store.page(
            FindingQuery(), now=NOW + timedelta(hours=48), half_life_h=HALF_LIFE_H
        )
        assert [f.title for f in later.items] == ["found later", "found now"]  # 900 vs 337

    async def test_filters(self, store: FindingStore) -> None:
        a = await store.record(finding("a", impact=100))
        b = await store.record(finding("b", impact=-900, domain="operations"))
        await store.record(finding("c", impact=None, kind=FindingKind.GROWTH_OPPORTUNITY))
        await store.record(finding("d", impact=50, kind=FindingKind.ANOMALY))
        await store.set_verdict(a.id, verdict(VerdictDecision.APPROVE))
        await store.set_verdict(b.id, verdict(VerdictDecision.HOLD))
        await store.set_disposition(
            b.id, Disposition(status=FindingStatus.DISMISSED, by="user:u-1", at=NOW)
        )
        assert await self.page(store, category=FindingCategory.GROWTH) == ["c"]
        assert await self.page(store, kind=FindingKind.ANOMALY) == ["d"]
        assert await self.page(store, domains=frozenset({"operations"})) == ["b"]
        assert await self.page(store, domains=frozenset()) == []
        assert set(await self.page(store, statuses=frozenset({FindingStatus.NEW}))) == {
            "a",
            "c",
            "d",
        }
        assert await self.page(store, verdict=VerdictDecision.HOLD) == ["b"]
        assert set(await self.page(store, no_verdict=True)) == {"c", "d"}
        assert await self.page(store, min_impact=Decimal(100)) == ["b", "a"]  # |-900| counts

    async def test_pages(self, store: FindingStore) -> None:
        for i in range(5):
            await store.record(finding(f"f{i}", impact=1000 - i))
        first = await store.page(FindingQuery(limit=2), now=NOW, half_life_h=HALF_LIFE_H)
        rest = await store.page(FindingQuery(limit=2, offset=4), now=NOW, half_life_h=HALF_LIFE_H)
        assert (first.total, [f.title for f in first.items]) == (5, ["f0", "f1"])
        assert (rest.total, [f.title for f in rest.items]) == (5, ["f4"])

    async def test_accept_dismiss_and_change_your_mind(self, store: FindingStore) -> None:
        stored = await store.record(finding())
        accepted = await store.set_disposition(
            stored.id, Disposition(status=FindingStatus.ACCEPTED, by="user:u-1", at=NOW)
        )
        assert accepted.status is FindingStatus.ACCEPTED
        dismissed = await store.set_disposition(
            stored.id,
            Disposition(status=FindingStatus.DISMISSED, by="user:u-2", at=NOW, note="known"),
        )
        assert (dismissed.status, dismissed.disposition) == (
            FindingStatus.DISMISSED,
            Disposition(status=FindingStatus.DISMISSED, by="user:u-2", at=NOW, note="known"),
        )
        assert await store.get(stored.id) == dismissed

    async def test_a_validation_is_kept_until_new_evidence(self, store: FindingStore) -> None:
        first = await store.record(finding())
        checked = Validation(
            status="mismatch",
            checks=(EvidenceCheck(index=0, status="mismatch", observed=1.0, recomputed=2.0),),
            checked_at=NOW,
            tolerance=0.001,
        )
        stored = await store.set_validation(first.id, checked)
        assert stored.validation == checked
        assert await store.get(first.id) == stored
        again = await store.record(finding(summary="Seen again."))
        assert again.id == first.id
        assert again.validation is None  # new evidence: not checked yet

    async def test_unknown_findings_cant_be_changed(self, store: FindingStore) -> None:
        with pytest.raises(NotFoundError):
            await store.set_validation(
                uuid4(),
                Validation(
                    status="verified",
                    checks=(EvidenceCheck(index=0, status="verified", observed=1.0),),
                    checked_at=NOW,
                    tolerance=0.0,
                ),
            )
        with pytest.raises(NotFoundError):
            await store.set_verdict(uuid4(), verdict())
        with pytest.raises(NotFoundError):
            await store.set_disposition(
                uuid4(), Disposition(status=FindingStatus.ACCEPTED, by="user:u-1", at=NOW)
            )
