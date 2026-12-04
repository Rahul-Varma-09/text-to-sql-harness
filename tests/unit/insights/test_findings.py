"""Findings (P7.1): identity across sweeps, the ranking order, and the insights service."""

import random
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from harness.core import (
    Disposition,
    FakeClock,
    FindingKind,
    FindingQuery,
    FindingStatus,
    Impact,
    InMemoryAuditLog,
    InMemoryFindingStore,
    NotFoundError,
    Principal,
    PrincipalKind,
    Role,
    VerdictDecision,
    freshness,
    rank_key,
    rank_score,
)
from harness.insights import InsightsService
from testkit.contracts.findings import HALF_LIFE_H, NOW, finding, verdict

RAVI = Principal(
    subject_id="u-ravi",
    kind=PrincipalKind.USER,
    display_name="Ravi",
    roles=frozenset({Role.ANALYST}),
)


# ------------------------------------------------------------------ identity


def test_the_same_finding_found_again_has_the_same_fingerprint() -> None:
    first = finding("Discounts above policy", key="2026-W47", confidence=0.6)
    again = finding(
        "Discounts above policy",
        key="2026-W47",
        confidence=0.9,
        summary="worse",
        impact=9999,
        age_h=-24,
        detector_version="1.1.0",
    )
    assert first.id != again.id
    assert first.fingerprint == again.fingerprint
    reordered = again.model_copy(update={"metrics": tuple(reversed(again.metrics))})
    assert reordered.fingerprint == first.fingerprint  # order of metrics doesn't matter


@pytest.mark.parametrize(
    "change",
    [
        {"key": "2026-W48"},
        {"segment": {"stores.city": "Mumbai"}},
        {"domain": "operations"},
        {"metrics": ("orders.revenue",)},
        {"detector": "anomaly"},
        {"kind": FindingKind.ANOMALY},
    ],
    ids=lambda c: next(iter(c)),
)
def test_what_makes_it_another_finding(change: dict[str, object]) -> None:
    base = finding("x", key="2026-W47")
    other = base.model_copy(update=change)
    assert other.fingerprint != base.fingerprint


def test_status_follows_the_disposition() -> None:
    accepted = Disposition(status=FindingStatus.ACCEPTED, by="user:u-1", at=NOW)
    ok = finding(disposition=accepted, status=FindingStatus.ACCEPTED)
    assert ok.status is FindingStatus.ACCEPTED
    with pytest.raises(ValidationError, match="status is new until"):
        finding(status=FindingStatus.DISMISSED)
    with pytest.raises(ValidationError, match="status is new until"):
        finding(disposition=accepted)
    with pytest.raises(ValidationError, match="can't make a finding new"):
        Disposition(status=FindingStatus.NEW, by="user:u-1", at=NOW)


# ------------------------------------------------------------------ ranking


@pytest.mark.parametrize(
    ("age_h", "expected"),
    [(0, 1.0), (HALF_LIFE_H, 0.5), (2 * HALF_LIFE_H, 0.25), (-48, 1.0)],
    ids=["just-found", "one-half-life", "two-half-lives", "found-after-now"],
)
def test_freshness_halves_every_half_life(age_h: float, expected: float) -> None:
    assert freshness(finding(age_h=age_h), NOW, HALF_LIFE_H) == pytest.approx(expected)


def test_the_score_is_impact_times_confidence_times_freshness() -> None:
    assert rank_score(finding(impact=2000, confidence=0.5), NOW, HALF_LIFE_H) == 1000
    assert rank_score(finding(impact=-2000, confidence=0.5), NOW, HALF_LIFE_H) == 1000  # a loss
    stale = finding(impact=2000, confidence=0.5, age_h=HALF_LIFE_H)
    assert rank_score(stale, NOW, HALF_LIFE_H) == pytest.approx(500)
    assert rank_score(finding(impact=None, confidence=0.5), NOW, HALF_LIFE_H) == 0.5


def test_any_money_ranks_above_no_money() -> None:
    tiny = finding("tiny", impact="0.01", confidence=0.01, age_h=1000)
    sure = finding("sure", impact=None, confidence=1.0)
    assert rank_key(tiny, NOW, HALF_LIFE_H) < rank_key(sure, NOW, HALF_LIFE_H)


ages = st.floats(min_value=0, max_value=500, allow_nan=False)
amounts = st.integers(min_value=1, max_value=10**7)
confidences = st.floats(min_value=0.01, max_value=1.0, allow_nan=False)


@settings(max_examples=40, deadline=None, derandomize=True, database=None)
@given(st.lists(st.tuples(amounts, confidences, ages), min_size=2, max_size=12), st.randoms())
def test_the_ranking_is_a_total_order_that_ignores_input_order(
    specs: list[tuple[int, float, float]], shuffle: random.Random
) -> None:
    findings = [
        finding(f"f{i}", impact=amount, confidence=conf, age_h=age)
        for i, (amount, conf, age) in enumerate(specs)
    ]
    ranked = sorted(findings, key=lambda f: rank_key(f, NOW, HALF_LIFE_H))
    shuffled = findings[:]
    shuffle.shuffle(shuffled)
    assert sorted(shuffled, key=lambda f: rank_key(f, NOW, HALF_LIFE_H)) == ranked
    scores = [rank_score(f, NOW, HALF_LIFE_H) for f in ranked]
    assert scores == sorted(scores, reverse=True)
    later = sorted(findings, key=lambda f: rank_key(f, NOW + timedelta(days=3), HALF_LIFE_H))
    assert [f.title for f in later] == [f.title for f in ranked]  # time decays all alike


# ------------------------------------------------------------------ the service


class Rig:
    def __init__(self) -> None:
        self.clock = FakeClock(NOW)
        self.audit = InMemoryAuditLog()
        self.store = InMemoryFindingStore()
        self.service = InsightsService(
            self.store, self.audit, self.clock, currency="INR", half_life_h=HALF_LIFE_H
        )


@pytest.fixture
def rig() -> Rig:
    return Rig()


async def test_recording_audits_first_and_later_sightings(rig: Rig) -> None:
    first = await rig.service.record(finding("x", impact=500))
    again = await rig.service.record(finding("x", impact=700))
    assert again.id == first.id
    entries = list(reversed(await rig.audit.entries(action_prefix="insights.finding")))
    assert [(e.action, e.actor, e.subject) for e in entries] == [
        ("insights.finding.detected", "detector:invariant_rules", str(first.id)),
        ("insights.finding.seen_again", "detector:invariant_rules", str(first.id)),
    ]
    assert (entries[1].details["times_seen"], entries[1].details["impact"]) == (2, "700")


async def test_a_finding_in_another_currency_is_refused(rig: Rig) -> None:
    dollars = finding(impact=None).model_copy(
        update={"impact": Impact(amount=Decimal(10), currency="USD", basis="x")}
    )
    with pytest.raises(ValueError, match="in USD; findings are kept in INR"):
        await rig.service.record(dollars)
    assert (await rig.service.inbox(FindingQuery())).total == 0


async def test_the_inbox_ranks_at_the_clocks_time(rig: Rig) -> None:
    await rig.service.record(finding("found later", impact=1000, age_h=-48))
    await rig.service.record(finding("found now", impact=1500))
    assert [f.title for f in (await rig.service.inbox(FindingQuery())).items] == [
        "found now",
        "found later",
    ]
    rig.clock.advance(timedelta(hours=48))
    assert [f.title for f in (await rig.service.inbox(FindingQuery())).items] == [
        "found later",
        "found now",
    ]


async def test_accepting_and_dismissing_are_labelled_beside_the_verdict(rig: Rig) -> None:
    stored = await rig.service.record(finding(verdict=verdict(VerdictDecision.HOLD)))
    accepted = await rig.service.accept(stored.id, RAVI, "real problem")
    assert accepted.status is FindingStatus.ACCEPTED
    assert accepted.disposition is not None
    assert (accepted.disposition.by, accepted.disposition.note) == ("user:u-ravi", "real problem")
    dismissed = await rig.service.dismiss(stored.id, RAVI)
    assert dismissed.status is FindingStatus.DISMISSED
    entry = (await rig.audit.entries(action_prefix="insights.finding."))[0]  # the newest
    assert (entry.action, entry.actor, entry.details["verdict"]) == (
        "insights.finding.dismissed",
        "user:u-ravi",
        "hold",
    )


async def test_an_unknown_finding_is_not_found(rig: Rig) -> None:
    with pytest.raises(NotFoundError):
        await rig.service.get(uuid4())
    with pytest.raises(NotFoundError):
        await rig.service.accept(uuid4(), RAVI)
