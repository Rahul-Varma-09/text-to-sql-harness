"""Independent re-validation of evidence (P7.6): findings made by the real detectors over a
small in-memory warehouse re-run to the same numbers; tampered evidence, changed data, a
failing source and evidence that can't be recomputed don't pass."""

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter

from harness.core import (
    AbsoluteRange,
    Aggregation,
    Dimension,
    Evidence,
    FakeClock,
    Filter,
    FilterOp,
    Finding,
    FindingQuery,
    Granularity,
    InMemoryAuditLog,
    InMemoryFindingStore,
    Measure,
    MeasureKind,
    Metric,
    QueryFailedError,
    QueryIR,
    QueryResult,
    RelativeRange,
    ResultColumn,
    SemanticModel,
    TimeWindow,
)
from harness.insights import (
    EvidenceValidator,
    GrowthDetector,
    GrowthSpec,
    InsightsService,
    RuleEngine,
    RuleRows,
    RuleSet,
    parse_rules,
    pinned,
    worst,
)
from harness.query import period_start, resolve_period
from harness.semantic import YamlSemanticStore
from testkit.contracts.findings import HALF_LIFE_H, NOW

REPO = Path(__file__).resolve().parents[3]
TODAY = NOW.date()  # 2026-12-04, the date evidence is stamped with
METHODS = ("UPI", "Card", "COD", "Wallet", "NetBanking", "PayLater")
AMOUNT = {"UPI": 1000, "Card": 1010, "COD": 990, "Wallet": 1020, "NetBanking": 980, "PayLater": 300}


def orders() -> list[dict[str, Any]]:
    """120 days of orders: two a day per method, UPI growing by one every ten days."""
    rows = []
    for back in range(1, 121):
        day = TODAY - timedelta(days=back)
        for method in METHODS:
            count = 2 + (120 - back) // 10 if method == "UPI" else 2
            for n in range(count):
                rows.append(
                    {
                        "order_date": day,
                        "payment_method": method,
                        "total_amount": AMOUNT[method],
                        "is_cancelled": int(n == 0 and method == "COD"),
                    }
                )
    return rows


def items() -> list[dict[str, Any]]:
    """200 baskets over 60 days: A in 50, B in 40 (30 with A), staples in all."""
    rows = []
    for i in range(200):
        held = (
            {"staples"}
            | ({"A"} if i < 50 else set())
            | ({"B"} if i < 30 or 100 <= i < 110 else set())
        )
        for item in sorted(held):
            rows.append(
                {
                    "created_ts": TODAY - timedelta(days=1 + i % 60),
                    "sales_order_id": f"o{i}",
                    "item_category": item,
                }
            )
    return rows


class Warehouse:
    """Answers any single-entity QueryIR over in-memory rows, as the semantic layer would."""

    def __init__(self, model: SemanticModel, tables: dict[str, list[dict[str, Any]]]) -> None:
        self.model, self.tables = model, tables
        self.cap = 100_000
        self.asked: list[QueryIR] = []
        self.down = False

    def _column(self, ref: str) -> str:
        member = self.model.resolve(ref)
        assert isinstance(member, Dimension)
        return member.column

    @staticmethod
    def _keeps(value: Any, f: Filter) -> bool:
        match f.op:
            case FilterOp.EQUALS | FilterOp.IN:
                return value in f.values
            case FilterOp.IS_NOT_SET:
                return value is None
            case FilterOp.BETWEEN:
                low, high = f.values
                return str(low) <= str(value) <= str(high)
        raise AssertionError(f.op)

    async def run(self, ir: QueryIR) -> RuleRows:
        self.asked.append(ir)
        if self.down:
            raise QueryFailedError("the source is down")
        entity = self.model.entity(ir.metrics[0].partition(".")[0])
        assert entity is not None
        assert ir.time is not None
        start, end = resolve_period(ir.time.period, TODAY)
        time_col = self._column(ir.time.dimension)
        kept = [
            r
            for r in self.tables[entity.name]
            if start <= r[time_col] <= end
            and all(self._keeps(r.get(self._column(f.member)), f) for f in ir.filters)
        ]
        grain = ir.time.granularity
        groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        for r in kept:
            key = tuple(r.get(self._column(d)) for d in ir.dimensions)
            if grain is not None:
                key += (f"{period_start(r[time_col], grain).isoformat()}T00:00:00.000",)
            groups.setdefault(key, []).append(r)
        if not ir.dimensions and grain is None:
            groups.setdefault((), [])
        keys = [*ir.dimensions]
        if grain is not None:
            keys.append(f"{ir.time.dimension}.{grain.value}")
        keys += ir.metrics
        rows = [(*k, *(self._aggregate(m, g) for m in ir.metrics)) for k, g in groups.items()]
        return RuleRows(
            keys=keys,
            result=QueryResult(
                columns=tuple(ResultColumn(name=k, native_type="x") for k in keys),
                rows=tuple(rows[: self.cap]),
                truncated=len(rows) > self.cap,
                elapsed_ms=1,
            ),
        )

    def _aggregate(self, ref: str, rows: list[dict[str, Any]]) -> float | None:
        metric = self.model.resolve(ref)
        assert isinstance(metric, Metric)
        entity = self.model.entity(ref.partition(".")[0])
        assert entity is not None
        for f in metric.filters:
            dim = entity.dimension(f.dimension)
            assert dim is not None
            rows = [r for r in rows if r.get(dim.column) in f.values]
        if metric.aggregation is Aggregation.COUNT:
            return len(rows)
        values = [r[metric.column or ""] for r in rows]
        return float(sum(values)) if values else None


class Rig:
    def __init__(self, model: SemanticModel) -> None:
        self.model = model
        self.clock = FakeClock(NOW)
        self.audit = InMemoryAuditLog()
        self.service = InsightsService(
            InMemoryFindingStore(), self.audit, self.clock, currency="INR", half_life_h=HALF_LIFE_H
        )
        self.warehouse = Warehouse(model, {"orders": orders(), "items": items()})
        self.validator = EvidenceValidator(
            self.warehouse, self.service, self.clock, tolerance=0.001
        )

    async def detect(self) -> list[Finding]:
        rules = RuleSet(parse_rules(RULE.encode()))
        engine = RuleEngine(
            rules,
            self.warehouse,
            self.service,
            self.clock,
            currency="INR",
            max_rows=1000,
            today=lambda: TODAY,
        )
        await engine.run(self.model)
        growth = GrowthDetector(
            [TypeAdapter(GrowthSpec).validate_python(s) for s in GROWTH],
            "v1@test",
            self.warehouse,
            self.service,
            self.clock,
            today=lambda: TODAY,
            currency="INR",
            max_rows=1000,
        )
        await growth.run(self.model)
        return list((await self.service.inbox(FindingQuery(limit=100))).items)


RULE = """
version: 1
rules:
  - id: method-revenue-cap
    title: Revenue per payment method above 60,000 in a week
    domain: sales
    type: limit
    query:
      metrics: [orders.revenue, orders.order_count]
      dimensions: [orders.payment_method]
      time: {dimension: orders.order_date, period: {kind: relative, unit: day, count: 7}}
    check: {metric: orders.revenue, max: 60000}
    sample: orders.order_count
    confidence: 0.9
    summary: "{segment}: {observed} against {expected}."
"""
WINDOW = {"kind": "relative", "unit": "day", "count": 90}
GROWTH: list[dict[str, Any]] = [
    {
        "id": "method-order-value",
        "type": "peer",
        "title": "Revenue per order",
        "domain": "sales",
        "metric": "orders.revenue",
        "per": "orders.order_count",
        "peers": "orders.payment_method",
        "time": "orders.order_date",
        "window": WINDOW,
        "good": "up",
    },
    {
        "id": "baskets",
        "type": "affinity",
        "title": "Categories bought together",
        "domain": "sales",
        "basket": "items.sales_order_id",
        "item": "items.item_category",
        "count": "items.line_count",
        "time": "items.created_at",
        "window": WINDOW,
    },
    {
        "id": "method-mix",
        "type": "channel",
        "title": "Orders",
        "domain": "sales",
        "metric": "orders.order_count",
        "channel": "orders.payment_method",
        "time": "orders.order_date",
    },
]


@pytest.fixture
async def rig() -> Rig:
    model = await YamlSemanticStore(REPO / "semantic" / "model").load()
    return Rig(model)


def by_kind(findings: list[Finding]) -> dict[MeasureKind, Finding]:
    out: dict[MeasureKind, Finding] = {}
    for f in findings:
        measure = f.evidence[0].measure
        assert measure is not None
        out.setdefault(measure.kind, f)
    return out


def tampered(finding: Finding, **changes: Any) -> Finding:
    evidence = finding.evidence[0].model_copy(update=changes)
    return finding.model_copy(update={"evidence": (evidence,)})


# ------------------------------------------------------------------ honest evidence


async def test_every_detectors_evidence_re_runs_to_its_number(rig: Rig) -> None:
    found = await rig.detect()
    kinds = by_kind(found)
    assert set(kinds) == {
        MeasureKind.VALUE,  # the rule
        MeasureKind.RATIO,  # PayLater behind its peers
        MeasureKind.PAIRS,  # A with B
        MeasureKind.SHARE_TREND,  # UPI's share rising
    }
    for f in found:
        validation = await rig.validator.check(f)
        assert validation.status == "verified", (f.title, validation.checks)
        (check,) = validation.checks
        assert check.recomputed == pytest.approx(f.evidence[0].observed, rel=1e-9)
    assert kinds[MeasureKind.RATIO].segment == {"orders.payment_method": "PayLater"}


async def test_the_result_is_kept_on_the_finding_and_audited(rig: Rig) -> None:
    f = (await rig.detect())[0]
    validated = await rig.validator.validate(f.id)
    assert validated.validation is not None
    assert validated.validation.status == "verified"
    assert validated.validation.checked_at == NOW
    assert (await rig.service.get(f.id)).validation == validated.validation
    (entry,) = [e for e in await rig.audit.entries() if e.action == "insights.finding.validated"]
    assert (entry.subject, entry.actor) == (str(f.id), "insights:evidence")
    assert entry.details["status"] == "verified"


async def test_rule_evidence_keeps_the_dates_it_ran_on(rig: Rig) -> None:
    rule = by_kind(await rig.detect())[MeasureKind.VALUE]
    time = rule.evidence[0].ir.time
    assert time is not None
    assert time.period == AbsoluteRange(start=date(2026, 11, 27), end=date(2026, 12, 3))


# ------------------------------------------------------------------ tampered evidence


async def test_tampered_numbers_fail(rig: Rig) -> None:
    for f in by_kind(await rig.detect()).values():
        lie = tampered(f, observed=f.evidence[0].observed * 1.1)
        validation = await rig.validator.check(lie)
        assert validation.status == "mismatch", f.title
        (check,) = validation.checks
        assert check.recomputed == pytest.approx(f.evidence[0].observed)
        assert "the finding says" in check.message


async def test_a_query_pointed_elsewhere_fails(rig: Rig) -> None:
    peer = by_kind(await rig.detect())[MeasureKind.RATIO]
    ir = peer.evidence[0].ir
    elsewhere = ir.model_copy(
        update={
            "filters": (
                Filter(member="orders.payment_method", op=FilterOp.EQUALS, values=("Card",)),
            )
        }
    )
    validation = await rig.validator.check(tampered(peer, ir=elsewhere))
    assert validation.status == "mismatch"
    assert validation.checks[0].recomputed == pytest.approx(1010)


async def test_a_swapped_measure_fails(rig: Rig) -> None:
    pairs = by_kind(await rig.detect())[MeasureKind.PAIRS]
    measure = pairs.evidence[0].measure
    assert measure is not None
    other = measure.model_copy(update={"items": ("A", "staples")})
    validation = await rig.validator.check(tampered(pairs, measure=other))
    assert validation.status == "mismatch"
    assert validation.checks[0].recomputed == 0  # the query only fetches A and B


async def test_changed_data_is_a_mismatch(rig: Rig) -> None:
    peer = by_kind(await rig.detect())[MeasureKind.RATIO]
    rig.warehouse.tables["orders"].append(
        {
            "order_date": TODAY - timedelta(days=3),
            "payment_method": "PayLater",
            "total_amount": 50_000,
            "is_cancelled": 0,
        }
    )
    validation = await rig.validator.check(peer)
    assert validation.status == "mismatch"
    assert "+" in validation.checks[0].message  # drifted up


# ------------------------------------------------------------------ what can't be checked


async def test_a_failing_source_or_a_cut_result(rig: Rig) -> None:
    f = by_kind(await rig.detect())[MeasureKind.VALUE]
    rig.warehouse.down = True
    failed = await rig.validator.check(f)
    assert failed.status == "failed"
    assert failed.checks[0].message == "the source is down"
    rig.warehouse.down = False
    rig.warehouse.cap = 0
    cut = await rig.validator.check(f)
    assert (cut.status, cut.checks[0].message) == (
        "unverifiable",
        "the re-run was cut at the row cap",
    )


def evidence(
    ir: QueryIR, observed: float, measure: Measure | None = None, sample: int = 1
) -> Evidence:
    return Evidence(
        ir=ir, measure=measure, observed=observed, sample_size=sample, as_of=NOW, result_hash="h"
    )


LAST_WEEK = TimeWindow(
    dimension="orders.order_date",
    period=AbsoluteRange(start=date(2026, 11, 27), end=date(2026, 12, 3)),
)


async def test_evidence_from_before_measures(rig: Rig) -> None:
    f = by_kind(await rig.detect())[MeasureKind.VALUE]
    one = QueryIR(metrics=("orders.order_count",), time=LAST_WEEK)
    week = 7 * (2 * 5 + 2 + 11)  # five methods at 2 a day, UPI at 13
    plain = f.model_copy(update={"evidence": (evidence(one, week),)})
    assert (await rig.validator.check(plain)).status == "verified"
    split = one.model_copy(update={"dimensions": ("orders.payment_method",)})
    vague = f.model_copy(update={"evidence": (evidence(split, week),)})
    result = await rig.validator.check(vague)
    assert result.status == "unverifiable"
    assert "doesn't say how" in result.checks[0].message


async def test_per_sample_and_shapes_that_dont_fit(rig: Rig) -> None:
    f = by_kind(await rig.detect())[MeasureKind.VALUE]
    count = QueryIR(metrics=("orders.order_count",), time=LAST_WEEK)
    per_member = Measure(kind=MeasureKind.PER_SAMPLE, metric="orders.order_count")
    week = 7 * 23
    ok = f.model_copy(update={"evidence": (evidence(count, week / 10, per_member, sample=10),)})
    assert (await rig.validator.check(ok)).status == "verified"
    zero = f.model_copy(update={"evidence": (evidence(count, 1, per_member, sample=0),)})
    assert (await rig.validator.check(zero)).checks[0].message == "the evidence's sample is 0"
    split = count.model_copy(update={"dimensions": ("orders.payment_method",)})
    value = Measure(kind=MeasureKind.VALUE, metric="orders.order_count")
    rows = f.model_copy(update={"evidence": (evidence(split, 1, value),)})
    assert "returns 6 rows" in (await rig.validator.check(rows)).checks[0].message


async def test_the_worst_piece_decides(rig: Rig) -> None:
    f = by_kind(await rig.detect())[MeasureKind.VALUE]
    good = f.evidence[0]
    bad = good.model_copy(update={"observed": good.observed + 1000})
    both = f.model_copy(update={"evidence": (good, bad)})
    validation = await rig.validator.check(both)
    assert [c.status for c in validation.checks] == ["verified", "mismatch"]
    assert validation.status == "mismatch"
    assert worst(["verified", "unverifiable", "failed", "mismatch"]) == "failed"


def test_a_relative_period_is_pinned_to_the_evidence_date() -> None:
    ir = QueryIR(
        metrics=("orders.order_count",),
        time=TimeWindow(
            dimension="orders.order_date", period=RelativeRange(unit=Granularity.WEEK, count=1)
        ),
    )
    time = pinned(ir, date(2026, 12, 4)).time
    assert time is not None
    assert time.period == AbsoluteRange(start=date(2026, 11, 23), end=date(2026, 11, 29))
    fixed = QueryIR(metrics=("orders.order_count",), time=LAST_WEEK)
    assert pinned(fixed, date(2030, 1, 1)) == fixed


def test_measures_say_what_they_need() -> None:
    with pytest.raises(ValueError, match="needs per"):
        Measure(kind=MeasureKind.RATIO, metric="orders.revenue")
    with pytest.raises(ValueError, match="needs dimension, basket"):
        Measure(kind=MeasureKind.PAIRS, metric="items.line_count", items=("A", "B"))
    with pytest.raises(ValueError, match="names 2 item"):
        Measure(
            kind=MeasureKind.PAIRS,
            metric="items.line_count",
            dimension="items.item_category",
            basket="items.sales_order_id",
            items=("A",),
        )
