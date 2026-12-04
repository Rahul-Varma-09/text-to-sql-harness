# ruff: noqa: E501
"""Invariant rules (P7.2): one fixture per rule type, the loader's refusals, and the engine
turning violations into findings."""

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from harness.core import (
    FakeClock,
    FilterOp,
    FindingKind,
    FindingQuery,
    InMemoryAuditLog,
    InMemoryFindingStore,
    QueryFailedError,
    QueryIR,
    QueryResult,
    ResultColumn,
)
from harness.insights import (
    InsightsService,
    RuleEngine,
    RuleError,
    RuleRows,
    RuleSet,
    load_rules,
    parse_rules,
    violations,
)
from harness.semantic import YamlSemanticStore
from testkit.contracts.findings import HALF_LIFE_H, NOW

REPO = Path(__file__).resolve().parents[3]

HEADER = "version: 3\nrules:\n"

DISCOUNTS = """
  - id: discounts-within-policy
    title: Discounts above 20% of order value
    domain: sales
    type: compare
    query:
      metrics: [orders.discounts, orders.gross_order_value, orders.order_count]
      dimensions: [orders.payment_method]
    check: {left: orders.discounts, op: "<=", right: orders.gross_order_value, factor: 0.2}
    sample: orders.order_count
    impact: {excess: true, basis: Discount beyond 20%.}
    summary: "{segment}: {observed} against {expected} over {sample} orders."
"""

CANCELLED_CAP = """
  - id: few-cancellations
    title: Too many cancellations
    domain: sales
    type: limit
    query:
      metrics: [orders.cancelled_orders, orders.order_count]
      dimensions: [orders.payment_method]
    check: {metric: orders.cancelled_orders, max: 5}
    sample: orders.order_count
    summary: "{segment}: {observed} cancelled, at most {expected}."
"""

VALUE_FLOOR = """
  - id: order-value-floor
    title: Average order value below the floor
    domain: sales
    type: limit
    query:
      metrics: [orders.avg_order_value, orders.revenue, orders.order_count]
      dimensions: [orders.payment_method]
    check: {metric: orders.avg_order_value, min: 100, max: 5000}
    sample: orders.order_count
    impact: {metric: orders.revenue, factor: 0.1, basis: Ten percent of the revenue at stake.}
    summary: "{segment}: {observed}, outside {expected}."
"""

BILLED = """
  - id: billed-covers-booked
    title: Billed below booked
    domain: operations
    type: compare
    query:
      metrics: [shipments.billed_value, shipments.booked_value, shipments.shipment_count]
      dimensions: [shipments.customer_city]
    check: {left: shipments.billed_value, op: ">=", right: shipments.booked_value, tolerance: 50}
    sample: shipments.shipment_count
    summary: "{segment}: billed {observed}, booked {expected}."
"""

BALANCED = """
  - id: crates-balance
    title: Crates out equal crates in
    domain: operations
    type: compare
    query:
      metrics: [trips.crates, trips.geo_coded_shipments, trips.trip_count]
    check: {left: trips.crates, op: "==", right: trips.geo_coded_shipments}
    sample: trips.trip_count
    summary: "{segment}: {observed} vs {expected}."
"""


def rule(text: str) -> Any:
    (loaded,) = parse_rules((HEADER + text).encode())
    return loaded


def rows(keys: list[str], *data: tuple[Any, ...], truncated: bool = False) -> RuleRows:
    columns = tuple(ResultColumn(name=k, native_type="Float64") for k in keys)
    result = QueryResult(columns=columns, rows=data, truncated=truncated, elapsed_ms=3)
    return RuleRows(keys=keys, result=result)


# ------------------------------------------------------------------ one fixture per type


def test_compare_with_a_factor() -> None:
    loaded = rule(DISCOUNTS)
    keys = ["orders.payment_method", *loaded.rule.query.metrics]
    found = violations(
        loaded.rule,
        rows(
            keys,
            ("upi", 150.0, 1000.0, 40),  # 150 > 200? no: passes
            ("card", 300.0, 1000.0, 12),  # 300 > 200: breaks, 100 over
            ("cash", None, 1000.0, 5),  # no data: skipped
        ),
    )
    (v,) = found
    assert v.segment == {"orders.payment_method": "card"}
    assert (v.observed, v.expected, v.sample, v.impact) == (300.0, 200.0, 12, Decimal("100.0"))


def test_limit_with_a_max() -> None:
    loaded = rule(CANCELLED_CAP)
    keys = ["orders.payment_method", "orders.cancelled_orders", "orders.order_count"]
    (v,) = violations(loaded.rule, rows(keys, ("upi", 5, 90), ("card", 9, 30)))
    assert (v.segment, v.observed, v.expected, v.impact) == (
        {"orders.payment_method": "card"},
        9.0,
        5.0,
        None,  # no impact declared
    )


def test_limit_with_both_bounds_and_an_impact_metric() -> None:
    loaded = rule(VALUE_FLOOR)
    keys = [
        "orders.payment_method",
        "orders.avg_order_value",
        "orders.revenue",
        "orders.order_count",
    ]
    found = violations(
        loaded.rule,
        rows(
            keys,
            ("upi", 80.0, 8000.0, 100),
            ("card", 600.0, 60000.0, 100),
            ("cod", 9000.0, 9000.0, 1),
        ),
    )
    assert [(v.segment["orders.payment_method"], v.expected, v.impact) for v in found] == [
        ("upi", 100.0, Decimal("800.0")),  # below the floor; 10% of revenue
        ("cod", 5000.0, Decimal("900.0")),  # above the ceiling
    ]


def test_compare_with_a_tolerance() -> None:
    loaded = rule(BILLED)
    keys = ["shipments.customer_city", *loaded.rule.query.metrics]
    found = violations(
        loaded.rule,
        rows(
            keys,
            ("Pune", 960.0, 1000.0, 10),
            ("Mumbai", 900.0, 1000.0, 10),
            ("Delhi", 1000.0, 1000.0, 10),
        ),
    )
    assert [v.segment["shipments.customer_city"] for v in found] == ["Mumbai"]  # Pune is within 50


def test_compare_for_equality_without_dimensions() -> None:
    loaded = rule(BALANCED)
    keys = list(loaded.rule.query.metrics)
    assert violations(loaded.rule, rows(keys, (40, 40, 3))) == []
    (v,) = violations(loaded.rule, rows(keys, (40, 38, 3)))
    assert (v.segment, v.observed, v.expected) == ({}, 40.0, 38.0)


def test_a_row_without_a_sample_is_skipped() -> None:
    loaded = rule(CANCELLED_CAP)
    keys = ["orders.payment_method", "orders.cancelled_orders", "orders.order_count"]
    assert violations(loaded.rule, rows(keys, ("upi", 50, None))) == []


# ------------------------------------------------------------------ loading


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("version: 1\nrules: [", "isn't valid YAML"),
        ("rules: []", "version"),
        (HEADER + CANCELLED_CAP.replace(", max: 5", ""), "a limit needs min, max"),
        (HEADER + VALUE_FLOOR.replace("min: 100", "min: 9000"), "min is above max"),
        (HEADER + CANCELLED_CAP.replace("type: limit", "type: compare"), "left: Field required"),
        (HEADER + DISCOUNTS.replace("type: compare", "type: limit"), "metric: Field required"),
        (
            HEADER + CANCELLED_CAP.replace("sample: orders.order_count", "sample: orders.revenue"),
            "doesn't ask for orders.revenue",
        ),
        (
            HEADER + DISCOUNTS.replace("{excess: true,", "{excess: true, metric: orders.revenue,"),
            "either a metric or the excess",
        ),
        (HEADER + DISCOUNTS.replace("{excess: true,", "{"), "either a metric or the excess"),
        (HEADER + CANCELLED_CAP.replace("domain: sales", "domain: sales\n    owner: me"), "owner"),
        (HEADER + CANCELLED_CAP.replace("id: few-cancellations", "id: Few Cancellations"), "id"),
        (
            HEADER
            + CANCELLED_CAP.replace(
                "dimensions: [orders.payment_method]",
                "dimensions: [orders.payment_method]\n      time: {dimension: orders.order_date, period: {kind: relative, unit: day, count: 7}, granularity: day}",
            ),
            "no time granularity",
        ),
    ],
    ids=[
        "bad-yaml",
        "no-version",
        "limit-without-bounds",
        "min-above-max",
        "limit-check-on-compare",
        "compare-check-on-limit",
        "sample-not-queried",
        "impact-both",
        "impact-neither",
        "unknown-field",
        "bad-id",
        "granular-period",
    ],
)
def test_a_bad_rule_is_refused(text: str, match: str) -> None:
    with pytest.raises(RuleError, match=match):
        parse_rules(text.encode(), origin="rules.yaml")


def test_versions_follow_the_file_and_each_rules_content() -> None:
    a, b = parse_rules((HEADER + CANCELLED_CAP + DISCOUNTS).encode())
    again, _ = parse_rules((HEADER + CANCELLED_CAP + DISCOUNTS.replace("0.2}", "0.25}")).encode())
    assert a.version.startswith("v3@")
    assert again.version == a.version  # the other rule changed, not this one
    _, changed = parse_rules((HEADER + CANCELLED_CAP + DISCOUNTS.replace("0.2}", "0.25}")).encode())
    assert changed.version != b.version


def test_loading_a_directory(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text(HEADER + CANCELLED_CAP)
    (tmp_path / "b.yaml").write_text(HEADER + DISCOUNTS)
    (tmp_path / "notes.txt").write_text("not a rule")
    assert [r.rule.id for r in load_rules(tmp_path).rules] == [
        "few-cancellations",
        "discounts-within-policy",
    ]
    (tmp_path / "c.yaml").write_text(HEADER + CANCELLED_CAP)
    with pytest.raises(RuleError, match="used more than once: few-cancellations"):
        load_rules(tmp_path)
    with pytest.raises(RuleError, match="doesn't exist"):
        load_rules(tmp_path / "missing")


async def test_the_shipped_rules_fit_the_seed_model() -> None:
    rules = load_rules(REPO / "insights" / "rules")
    model = await YamlSemanticStore(REPO / "semantic" / "model").load()
    assert len(rules) >= 3
    assert {r.rule.type for r in rules.rules} == {"limit", "compare"}
    assert rules.check(model, max_rows=1000) == {}


# ------------------------------------------------------------------ the engine


class FakeRunner:
    def __init__(self, answers: dict[tuple[str, ...], RuleRows | Exception]) -> None:
        self.answers = answers
        self.asked: list[QueryIR] = []

    async def run(self, ir: QueryIR) -> RuleRows:
        self.asked.append(ir)
        answer = self.answers[ir.metrics]
        if isinstance(answer, Exception):
            raise answer
        return answer


class Rig:
    def __init__(self, text: str, answers: dict[tuple[str, ...], RuleRows | Exception]) -> None:
        self.clock = FakeClock(NOW)
        self.store = InMemoryFindingStore()
        self.service = InsightsService(
            self.store, InMemoryAuditLog(), self.clock, currency="INR", half_life_h=HALF_LIFE_H
        )
        self.runner = FakeRunner(answers)
        self.engine = RuleEngine(
            RuleSet(parse_rules((HEADER + text).encode())),
            self.runner,
            self.service,
            self.clock,
            currency="INR",
            max_rows=1000,
        )

    async def model(self) -> Any:
        return await YamlSemanticStore(REPO / "semantic" / "model").load()


DISCOUNT_KEYS = [
    "orders.payment_method",
    "orders.discounts",
    "orders.gross_order_value",
    "orders.order_count",
]
CANCEL_KEYS = ["orders.payment_method", "orders.cancelled_orders", "orders.order_count"]


async def test_violations_become_findings_with_evidence() -> None:
    rig = Rig(
        DISCOUNTS + CANCELLED_CAP,
        {
            ("orders.discounts", "orders.gross_order_value", "orders.order_count"): rows(
                DISCOUNT_KEYS, ("card", 300.0, 1000.0, 12), ("upi", 10.0, 1000.0, 40)
            ),
            ("orders.cancelled_orders", "orders.order_count"): rows(CANCEL_KEYS, ("upi", 1, 40)),
        },
    )
    outcomes = await rig.engine.run(await rig.model())
    assert [(o.rule_id, o.status, o.rows, o.violations) for o in outcomes] == [
        ("discounts-within-policy", "violated", 2, 1),
        ("few-cancellations", "ok", 1, 0),
    ]
    (f,) = (await rig.service.inbox(FindingQuery())).items
    assert f.kind is FindingKind.INVARIANT_VIOLATION
    assert (f.domain, f.key, f.segment) == (
        "sales",
        "discounts-within-policy",
        {"orders.payment_method": "card"},
    )
    assert f.title == "Discounts above 20% of order value (payment method card)"
    assert f.summary == "payment method card: 300 against 200 over 12 orders."
    assert f.metrics == ("orders.discounts", "orders.gross_order_value")
    assert f.impact is not None
    assert (f.impact.amount, f.impact.currency, f.impact.basis) == (
        Decimal("100.0"),
        "INR",
        "Discount beyond 20%.",
    )
    assert (f.confidence, f.detector) == (0.9, "invariant_rules")
    assert f.detector_version.startswith("discounts-within-policy@v3@")
    (evidence,) = f.evidence
    assert (evidence.observed, evidence.expected, evidence.sample_size, evidence.as_of) == (
        300.0,
        200.0,
        12,
        NOW,
    )
    narrowed = evidence.ir.filters[-1]
    assert (narrowed.member, narrowed.op, narrowed.values) == (
        "orders.payment_method",
        FilterOp.EQUALS,
        ("card",),
    )
    assert evidence.result_hash.startswith("sha256:")


async def test_the_same_breach_tomorrow_updates_the_same_finding() -> None:
    answers: dict[tuple[str, ...], RuleRows | Exception] = {
        ("orders.cancelled_orders", "orders.order_count"): rows(CANCEL_KEYS, ("card", 9, 30)),
    }
    rig = Rig(CANCELLED_CAP, answers)
    await rig.engine.run(await rig.model())
    answers[("orders.cancelled_orders", "orders.order_count")] = rows(CANCEL_KEYS, ("card", 12, 31))
    await rig.engine.run(await rig.model())
    page = await rig.service.inbox(FindingQuery())
    (f,) = page.items
    assert (page.total, f.times_seen, f.evidence[0].observed) == (1, 2, 12.0)


async def test_a_failing_or_unfit_rule_doesnt_stop_the_others() -> None:
    unknown = CANCELLED_CAP.replace("few-cancellations", "ghost-metric").replace(
        "orders.cancelled_orders", "orders.refunds"
    )
    rig = Rig(
        DISCOUNTS + unknown + CANCELLED_CAP,
        {
            (
                "orders.discounts",
                "orders.gross_order_value",
                "orders.order_count",
            ): QueryFailedError("the SQL validator refused the rule's query (too_costly)"),
            ("orders.cancelled_orders", "orders.order_count"): rows(
                CANCEL_KEYS, ("card", 9, 30), truncated=True
            ),
        },
    )
    outcomes = {o.rule_id: o for o in await rig.engine.run(await rig.model())}
    assert outcomes["discounts-within-policy"].status == "failed"
    assert "too_costly" in outcomes["discounts-within-policy"].message
    assert outcomes["ghost-metric"].status == "skipped"
    assert "orders.refunds" in outcomes["ghost-metric"].message
    assert (outcomes["few-cancellations"].status, outcomes["few-cancellations"].message) == (
        "violated",
        "the result was cut at the row cap",
    )
    assert [ir.metrics for ir in rig.runner.asked] == [
        ("orders.discounts", "orders.gross_order_value", "orders.order_count"),
        ("orders.cancelled_orders", "orders.order_count"),
    ]  # the unfit rule never ran


def test_the_container_loads_the_rules(settings: Any, telemetry: Any) -> None:
    from app.container import build_container

    engine = build_container(settings, telemetry=telemetry).rule_engine
    assert {r.rule.id for r in engine.rules.rules} >= {
        "discounts-within-policy",
        "billed-covers-booked",
    }


async def test_a_row_without_a_dimension_value_is_its_own_segment() -> None:
    answers: dict[tuple[str, ...], RuleRows | Exception] = {
        ("orders.cancelled_orders", "orders.order_count"): rows(
            CANCEL_KEYS, ("card", 9, 30), (None, 8, 20)
        ),
    }
    rig = Rig(CANCELLED_CAP, answers)
    await rig.engine.run(await rig.model())
    found = {f.title: f for f in (await rig.service.inbox(FindingQuery())).items}
    unset = found["Too many cancellations (payment method not set)"]
    assert unset.segment == {}
    narrowed = unset.evidence[0].ir.filters[-1]
    assert (narrowed.member, narrowed.op) == ("orders.payment_method", FilterOp.IS_NOT_SET)
    card = found["Too many cancellations (payment method card)"]
    assert unset.fingerprint != card.fingerprint


def test_rows_below_the_minimum_sample_are_skipped() -> None:
    loaded = rule(
        CANCELLED_CAP.replace(
            "sample: orders.order_count", "sample: orders.order_count\n    min_sample: 20"
        )
    )
    keys = ["orders.payment_method", "orders.cancelled_orders", "orders.order_count"]
    found = violations(loaded.rule, rows(keys, ("upi", 9, 19), ("card", 9, 20)))
    assert [v.segment["orders.payment_method"] for v in found] == ["card"]
