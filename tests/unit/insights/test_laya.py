"""Laya v2 (P7.7): table-driven verdicts, money never auto-approved, the rules loader, and
thresholds only the owning Domain Head changes."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from harness.core import (
    AccessDeniedError,
    Evidence,
    EvidenceCheck,
    FakeClock,
    Finding,
    FindingCategory,
    FindingKind,
    Impact,
    InMemoryAuditLog,
    InMemoryEventStore,
    InMemoryFindingStore,
    Principal,
    PrincipalKind,
    QueryIR,
    Role,
    Validation,
    VerdictDecision,
)
from harness.insights import (
    InsightsService,
    Laya,
    LayaError,
    LayaRules,
    LayaThresholds,
    Thresholds,
    evaluate,
    facts,
    load_laya,
)
from testkit.contracts.findings import HALF_LIFE_H, NOW

REPO = Path(__file__).resolve().parents[3]
RULES = load_laya(REPO / "laya" / "rules")
DEFAULTS = Thresholds(min_sample=30, max_freshness_h=24, min_confidence=0.6)
APPROVE, HOLD, REJECT = VerdictDecision.APPROVE, VerdictDecision.HOLD, VerdictDecision.REJECT


def finding(
    *,
    validation: str | None = "verified",
    sample: int = 100,
    age_h: float = 1,
    confidence: float = 0.9,
    money: float | None = None,
    domain: str = "sales",
) -> Finding:
    as_of = NOW - timedelta(hours=age_h)
    checked = (
        Validation(
            status=validation,  # type: ignore[arg-type]
            checks=(EvidenceCheck(index=0, status=validation, observed=1.0),),  # type: ignore[arg-type]
            checked_at=NOW,
            tolerance=0.001,
        )
        if validation
        else None
    )
    return Finding(
        kind=FindingKind.ANOMALY,
        category=FindingCategory.MISTAKE,
        domain=domain,
        title="Weekly revenue fell",
        summary="Down.",
        metrics=("orders.revenue",),
        evidence=(
            Evidence(
                ir=QueryIR(metrics=("orders.revenue",)),
                observed=1.0,
                sample_size=sample,
                as_of=as_of,
                result_hash="h",
            ),
        ),
        impact=Impact(amount=Decimal(str(money)), currency="INR", basis="b") if money else None,
        confidence=confidence,
        detector="anomaly",
        detector_version="v1",
        detected_at=as_of,
        validation=checked,
    )


# ------------------------------------------------------------------ verdicts, by table


CASES: list[tuple[str, dict[str, Any], VerdictDecision, tuple[str, ...]]] = [
    ("checked and solid", {}, APPROVE, ("checked-and-solid",)),
    ("money waits for a person", {"money": 5000}, HOLD, ("laya:money", "checked-and-solid")),
    ("tampered or moved", {"validation": "mismatch"}, REJECT, ("evidence-does-not-reproduce",)),
    ("not re-run yet", {"validation": None}, HOLD, ("evidence-not-checked",)),
    ("re-run failed", {"validation": "failed"}, HOLD, ("evidence-not-checked",)),
    ("can't be recomputed", {"validation": "unverifiable"}, HOLD, ("evidence-not-checked",)),
    ("too few records", {"sample": 29}, HOLD, ("small-sample",)),
    ("exactly enough records", {"sample": 30}, APPROVE, ("checked-and-solid",)),
    ("stale", {"age_h": 30}, HOLD, ("stale-evidence",)),
    ("unsure detector", {"confidence": 0.5}, HOLD, ("low-confidence",)),
    (
        "reject beats hold",
        {"validation": "mismatch", "sample": 3},
        REJECT,
        ("evidence-does-not-reproduce",),
    ),
    (
        "every hold is a reason",
        {"sample": 3, "age_h": 48},
        HOLD,
        ("small-sample", "stale-evidence"),
    ),
    (
        "money and a mismatch",
        {"money": 10, "validation": "mismatch"},
        REJECT,
        ("evidence-does-not-reproduce",),
    ),
]


@pytest.mark.parametrize(("name", "traits", "decision", "rules"), CASES, ids=[c[0] for c in CASES])
def test_verdicts(
    name: str, traits: dict[str, Any], decision: VerdictDecision, rules: tuple[str, ...]
) -> None:
    verdict = evaluate(finding(**traits), RULES, DEFAULTS, NOW).verdict
    assert (verdict.decision, verdict.rule_ids) == (decision, rules)
    assert len(verdict.reasons) == len(rules)
    assert verdict.version == RULES.version
    assert verdict.decided_at == NOW


def test_reasons_name_the_facts_and_thresholds() -> None:
    verdict = evaluate(finding(sample=12), RULES, DEFAULTS, NOW).verdict
    assert verdict.reasons == ("Only 12 records behind it; 30 are wanted before acting unseen.",)
    money = evaluate(finding(money=1), RULES, DEFAULTS, NOW).verdict
    assert money.reasons[0] == "Money is at stake: a person approves it, never Laya alone."


def test_the_facts() -> None:
    f = finding(sample=12, age_h=5.5, money=-900, validation=None)
    assert facts(f, NOW) == {
        "validation": "none",
        "confidence": 0.9,
        "sample_size": 12,
        "freshness_h": 5.5,
        "impact": 900.0,
        "money": True,
        "kind": "anomaly",
        "category": "mistake",
        "domain": "sales",
        "detector": "anomaly",
        "times_seen": 1,
    }


def rules(text: str) -> LayaRules:
    return LayaRules.model_validate(
        {"version": "test", "rules": __import__("yaml").safe_load(text)}
    )


def test_no_rule_matching_is_a_hold() -> None:
    only = rules("[{id: r, verdict: reject, when: {kind: [invariant_violation]}, reason: x}]")
    verdict = evaluate(finding(), only, DEFAULTS, NOW).verdict
    assert (verdict.decision, verdict.rule_ids) == (HOLD, ("laya:no-rule",))


EVERYTHING = rules("[{id: always, verdict: approve, reason: Always.}]")


@settings(derandomize=True, database=None, max_examples=100)
@given(
    validation=st.sampled_from(["verified", "mismatch", "unverifiable", "failed", None]),
    sample=st.integers(0, 1000),
    age_h=st.floats(0, 200),
    confidence=st.floats(0, 1),
    money=st.floats(0.01, 1e7),
)
def test_money_never_auto_approves(
    validation: str | None, sample: int, age_h: float, confidence: float, money: float
) -> None:
    f = finding(
        validation=validation, sample=sample, age_h=age_h, confidence=confidence, money=money
    )
    for ruleset in (RULES, EVERYTHING):  # even rules that approve everything
        assert evaluate(f, ruleset, DEFAULTS, NOW).verdict.decision is not APPROVE


# ------------------------------------------------------------------ the rules files


def write(tmp_path: Path, text: str, name: str = "rules.yaml") -> Path:
    (tmp_path / name).write_text(text)
    return tmp_path


@pytest.mark.parametrize(
    ("text", "message"),
    [
        (
            "version: 1\nrules: [{id: a, verdict: hold, when: {mood: [x]}, reason: r}]",
            "'mood' isn't a fact",
        ),
        (
            "version: 1\nrules: [{id: a, verdict: hold, when: {domain: {lt: 3}}, reason: r}]",
            "isn't a number",
        ),
        (
            "version: 1\nrules: [{id: a, verdict: hold, when: {impact: {gt: $budget}}, reason: r}]",
            "isn't a threshold",
        ),
        (
            "version: 1\nrules: [{id: a, verdict: hold, when: {impact: {}}, reason: r}]",
            "at least one of",
        ),
        (
            "version: 1\nrules: [{id: a, verdict: hold, reason: 'is {mood}'}]",
            "names something unknown",
        ),
        ("version: 1\nrules: [{id: a, verdict: maybe, reason: r}]", "verdict"),
        (
            "version: 1\nrules: [{id: a, verdict: hold, reason: r},"
            " {id: a, verdict: hold, reason: r}]",
            "used more than once: a",
        ),
        ("version: 1\nrules: []", "no Laya rules"),
        ("version: [", "isn't valid YAML"),
    ],
)
def test_bad_rules_are_refused(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(LayaError, match=message):
        load_laya(write(tmp_path, text))


def test_loading(tmp_path: Path) -> None:
    with pytest.raises(LayaError, match="doesn't exist"):
        load_laya(tmp_path / "missing")
    assert RULES.version.startswith("v1@")
    assert [r.id for r in RULES.rules][-1] == "checked-and-solid"
    base = "version: 2\nrules: [{id: a, verdict: hold, reason: r}]"
    first = load_laya(write(tmp_path, base)).version
    assert first.startswith("v2@")
    changed = load_laya(write(tmp_path, base.replace("reason: r", "reason: s"))).version
    assert changed != first  # any change is a new version


# ------------------------------------------------------------------ thresholds


def person(*roles: Role, domains: frozenset[str] = frozenset(), sid: str = "u-1") -> Principal:
    return Principal(
        subject_id=sid,
        kind=PrincipalKind.USER,
        display_name=sid,
        roles=frozenset(roles),
        domains=domains,
    )


SALES_HEAD = person(Role.DOMAIN_HEAD, domains=frozenset({"sales"}), sid="u-priya")
OPS_HEAD = person(Role.DOMAIN_HEAD, domains=frozenset({"operations"}), sid="u-kiran")
ADMIN = person(Role.ADMIN, sid="u-admin")
ANALYST = person(Role.ANALYST, sid="u-asha")


class Rig:
    def __init__(self) -> None:
        self.clock = FakeClock(NOW)
        self.audit = InMemoryAuditLog()
        self.events = InMemoryEventStore()
        self.service = InsightsService(
            InMemoryFindingStore(), self.audit, self.clock, currency="INR", half_life_h=HALF_LIFE_H
        )
        self.thresholds = LayaThresholds(DEFAULTS, self.events, self.audit, self.clock)
        self.laya = Laya(RULES, self.thresholds, self.service, self.clock)


async def test_a_domain_head_overrides_their_domain_only() -> None:
    rig = Rig()
    after = await rig.thresholds.set("sales", {"min_sample": 50}, SALES_HEAD, "pilot data is thin")
    assert after == DEFAULTS.model_copy(update={"min_sample": 50})
    assert await rig.thresholds.for_domain("sales") == after
    assert await rig.thresholds.for_domain("operations") == DEFAULTS
    assert await rig.thresholds.overrides() == {"sales": {"min_sample": 50}}
    # the same finding, judged by each domain's bar
    assert (await rig.laya.judge(finding(sample=40))).verdict.decision is HOLD
    assert (
        await rig.laya.judge(finding(sample=40, domain="operations"))
    ).verdict.decision is APPROVE
    # kept as events: another instance over the same store sees them
    again = LayaThresholds(DEFAULTS, rig.events, rig.audit, rig.clock)
    assert await again.for_domain("sales") == after


@pytest.mark.parametrize(
    "who",
    [OPS_HEAD, ADMIN, ANALYST, person(Role.ADMIN, Role.ANALYST, sid="u-root")],
    ids=["another domain's head", "an admin", "an analyst", "admin and analyst"],
)
async def test_only_the_owning_domain_head_changes_thresholds(who: Principal) -> None:
    rig = Rig()
    with pytest.raises(AccessDeniedError, match="only the sales Domain Head"):
        await rig.thresholds.set("sales", {"min_sample": 5}, who)
    with pytest.raises(AccessDeniedError):
        await rig.thresholds.reset("sales", who)
    assert await rig.thresholds.overrides() == {}
    assert await rig.audit.entries(action_prefix="laya.") == ()


@pytest.mark.parametrize(
    ("changes", "message"),
    [({"min_confidence": 2}, "min_confidence"), ({"budget": 1}, "no such threshold: budget")],
)
async def test_bad_values_are_refused(changes: dict[str, Any], message: str) -> None:
    rig = Rig()
    with pytest.raises(LayaError, match=message):
        await rig.thresholds.set("sales", changes, SALES_HEAD)


async def test_overrides_clear_and_reset_and_every_change_is_audited() -> None:
    rig = Rig()
    await rig.thresholds.set("sales", {"min_sample": 50, "max_freshness_h": 48}, SALES_HEAD)
    rig.clock.advance(timedelta(minutes=1))
    cleared = await rig.thresholds.set("sales", {"min_sample": None}, SALES_HEAD)
    assert cleared == DEFAULTS.model_copy(update={"max_freshness_h": 48})
    assert await rig.thresholds.overrides() == {"sales": {"max_freshness_h": 48}}
    await rig.thresholds.reset("sales", SALES_HEAD, "back to normal")
    assert await rig.thresholds.overrides() == {}
    entries = list(reversed(await rig.audit.entries(action_prefix="laya.")))
    assert [(e.action, e.actor, e.subject) for e in entries] == [
        ("laya.thresholds.changed", "user:u-priya", "sales")
    ] * 3
    assert entries[0].details["before"] == DEFAULTS.model_dump()
    assert entries[0].details["after"]["min_sample"] == 50  # type: ignore[index, call-overload]
    assert entries[2].details["after"] == DEFAULTS.model_dump()
    assert entries[2].note == "back to normal"


# ------------------------------------------------------------------ reviewing a stored finding


async def test_review_keeps_the_verdict_and_audits_what_it_was_judged_on() -> None:
    rig = Rig()
    stored = await rig.service.record(finding(sample=12))
    reviewed = await rig.laya.review(stored.id)
    assert reviewed.verdict is not None
    assert reviewed.verdict.decision is HOLD
    assert (await rig.service.get(stored.id)).verdict == reviewed.verdict
    (entry,) = await rig.audit.entries(action_prefix="insights.finding.judged")
    assert (entry.actor, entry.subject) == ("laya", str(stored.id))
    assert entry.details["decision"] == "hold"
    assert entry.details["rules"] == ["small-sample"]
    assert entry.details["version"] == RULES.version
    assert entry.details["facts"]["sample_size"] == 12  # type: ignore[index, call-overload]
    assert entry.details["thresholds"] == DEFAULTS.model_dump()
    assert entry.note.startswith("Only 12 records")
    # a person's call is audited beside Laya's: the pair the agreement eval reads
    await rig.service.dismiss(stored.id, ANALYST, "known issue")
    (dismissed,) = await rig.audit.entries(action_prefix="insights.finding.dismissed")
    assert dismissed.details["verdict"] == "hold"
