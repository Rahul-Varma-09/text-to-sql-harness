"""Growth detectors (P7.5): small synthetic datasets with known answers for each detector,
then the engine turning them into findings."""

import random
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from pydantic import TypeAdapter

from harness.core import (
    FakeClock,
    FindingKind,
    FindingQuery,
    InMemoryAuditLog,
    InMemoryFindingStore,
    QueryFailedError,
    QueryIR,
    QueryResult,
    ResultColumn,
    SemanticModel,
)
from harness.insights import (
    GrowthDetector,
    GrowthError,
    GrowthSpec,
    InsightsService,
    RuleRows,
    affinities,
    cohort_shifts,
    kendall_tau,
    lagging_peers,
    load_growth,
    quantile,
    share_shifts,
    trend_confidence,
)
from harness.insights.growth import fit
from harness.semantic import YamlSemanticStore
from testkit.contracts.findings import HALF_LIFE_H, NOW

REPO = Path(__file__).resolve().parents[3]
TODAY = date(2026, 12, 4)


def noisy(n: int, centre: float, width: float, seed: int) -> list[float]:
    rng = random.Random(seed)  # noqa: S311 - synthetic test data
    return [centre + rng.uniform(-width, width) for _ in range(n)]


# ------------------------------------------------------------------ helpers


def test_quantile_and_kendall_tau() -> None:
    assert quantile([4, 1, 3, 2], 0.75) == pytest.approx(3.25)
    assert quantile([5], 0.9) == 5
    assert kendall_tau([1, 2, 3, 4]) == 1
    assert kendall_tau([4, 3, 2, 1]) == -1
    assert kendall_tau([1, 3, 2]) == pytest.approx(1 / 3)
    assert kendall_tau([7]) == 0


def test_trend_confidence() -> None:
    assert trend_confidence(0.5, 0.5) == 0.5
    assert trend_confidence(-1.0, 0.5) == 0.99
    assert trend_confidence(0.75, 0.5) == pytest.approx(0.745)


# ------------------------------------------------------------------ peers


CITIES = ("Mumbai", "Pune", "Bengaluru", "Delhi", "Hyderabad", "Chennai", "Kolkata", "Jaipur")


def test_a_peer_far_behind_is_sized_against_the_top_quarter() -> None:
    rates = dict(zip(CITIES, noisy(8, 1000, 30, seed=1), strict=True))
    rates["Pune"] = 600  # far behind
    rows = {c: (r * 200, 200.0) for c, r in rates.items()}
    (p,) = lagging_peers(rows, good="up", benchmark=0.75, threshold=2.0, min_volume=5, min_peers=5)
    others = sorted(rates.values())
    assert p.key == "Pune"
    assert p.rate == pytest.approx(600)
    assert p.benchmark == pytest.approx(quantile(others, 0.75))
    assert p.gap == pytest.approx((p.benchmark - 600) * 200)
    assert p.z < -2


def test_lower_is_better_flags_the_highest() -> None:
    rates = dict(zip(CITIES, noisy(8, 0.05, 0.005, seed=2), strict=True))
    rates["Delhi"] = 0.2  # cancels four times as often
    rows = {c: (r * 400, 400.0) for c, r in rates.items()}
    (p,) = lagging_peers(
        rows, good="down", benchmark=0.75, threshold=2.0, min_volume=5, min_peers=5
    )
    assert p.key == "Delhi"
    assert p.benchmark == pytest.approx(quantile(list(rates.values()), 0.25))
    assert p.gap == pytest.approx((0.2 - p.benchmark) * 400)  # cancellations avoided


def test_no_peer_is_flagged_when_they_are_alike_few_or_small() -> None:
    alike = {c: (r * 100, 100.0) for c, r in zip(CITIES, noisy(8, 50, 2, seed=3), strict=True)}
    kw: dict[str, Any] = {"good": "up", "benchmark": 0.75, "threshold": 2.0, "min_peers": 5}
    assert lagging_peers(alike, min_volume=5, **kw) == []
    few = {"Pune": (10.0, 100.0), "Delhi": (50.0, 100.0), "Mumbai": (52.0, 100.0)}
    assert lagging_peers(few, min_volume=5, **kw) == []
    tiny = dict(alike) | {"Jaipur": (1.0, 2.0)}  # far behind, on two orders: not judged
    assert lagging_peers(tiny, min_volume=5, **kw) == []


# ------------------------------------------------------------------ baskets


def baskets_with_a_planted_pair() -> dict[int, frozenset[str]]:
    """200 baskets: A in 50, B in 40 (30 of them with A); C in every 4th, by chance."""
    out: dict[int, set[str]] = {i: {"staples"} for i in range(200)}
    for i in range(50):
        out[i].add("A")
    for i in range(30):
        out[i].add("B")
    for i in range(100, 110):
        out[i].add("B")
    for i in range(0, 200, 4):
        out[i].add("C")
    return {k: frozenset(v) for k, v in out.items()}


def test_a_planted_pair_is_found_and_chance_is_not() -> None:
    (pair,) = affinities(
        baskets_with_a_planted_pair(), min_support=5, min_lift=1.5, min_confidence=0.1, threshold=3
    )
    assert {pair.antecedent, pair.consequent} == {"A", "B"}
    assert pair.lift == pytest.approx(30 / (50 * 40 / 200))  # 3.0, the same either way
    assert pair.together == 30
    assert pair.baskets == 200
    assert pair.expected == pytest.approx(10)
    assert pair.z > 3
    if pair.antecedent == "A":
        assert (pair.confidence, pair.missing) == (0.6, 20)
        assert pair.otherwise == pytest.approx(10 / 150)
    else:
        assert (pair.confidence, pair.otherwise, pair.missing) == (0.75, 0.125, 10)


def test_support_lift_and_confidence_gate_pairs() -> None:
    baskets = baskets_with_a_planted_pair()
    kw: dict[str, Any] = {"min_lift": 1.5, "min_confidence": 0.1, "threshold": 3}
    assert affinities(baskets, min_support=31, **kw) == []  # only 30 together
    assert affinities(baskets, min_support=5, **(kw | {"min_lift": 3.5})) == []
    assert affinities(baskets, min_support=5, **(kw | {"min_confidence": 0.8})) == []
    assert affinities({}, min_support=1, **kw) == []


# ------------------------------------------------------------------ cohorts


def test_the_newest_cohort_ahead_at_its_age() -> None:
    matrix: list[list[float | None]] = [[v, 0.6, 0.4] for v in noisy(10, 1.0, 0.05, seed=4)]
    matrix += [[1.02, 0.61], [1.8]]  # the newest is far ahead in its first period
    (s,) = cohort_shifts(matrix, threshold=3.0, min_history=4)
    assert (s.cohort, s.age, s.value) == (11, 0, 1.8)
    assert s.expected == pytest.approx(sorted(r[0] for r in matrix[:11])[5])  # type: ignore[type-var]
    assert s.z > 3
    assert s.history == 11


def test_a_cohort_behind_and_too_little_history() -> None:
    matrix: list[list[float | None]] = [[1.0, v] for v in noisy(6, 0.6, 0.02, seed=5)]
    matrix += [[1.0, 0.2]]
    (s,) = cohort_shifts(matrix, threshold=3.0, min_history=4)
    assert (s.age, s.value) == (1, 0.2)
    assert s.z < -3
    assert cohort_shifts(matrix[-3:], threshold=3.0, min_history=4) == []
    row: list[float | None] = [1.0, 0.6]
    small: list[list[float | None]] = [row] * 6 + [[None, None]]  # too small: None
    assert cohort_shifts(small, threshold=3.0, min_history=4) == []


# ------------------------------------------------------------------ channels


def test_a_steady_share_shift_is_found_and_a_flat_one_is_not() -> None:
    rng = random.Random(6)  # noqa: S311
    app = [400 + 20 * i + rng.uniform(-5, 5) for i in range(12)]
    web = [600 - 20 * i + rng.uniform(-5, 5) for i in range(12)]
    flat = [200 + rng.uniform(-10, 10) for _ in range(12)]
    found = share_shifts({"app": app, "web": web, "phone": flat}, min_shift=0.05, min_tau=0.5)
    assert [s.key for s in found] == ["app", "web"] or [s.key for s in found] == ["web", "app"]
    by = {s.key: s for s in found}
    assert by["app"].shift > 0.1
    assert by["web"].shift < -0.1
    assert by["app"].tau > 0.8
    assert by["app"].shift == pytest.approx(-by["web"].shift, abs=0.03)


def test_one_odd_period_is_not_a_shift() -> None:
    a = [500.0] * 12
    a[-1] = 900  # one spike
    b = [500.0] * 12
    assert share_shifts({"a": a, "b": b}, min_shift=0.05, min_tau=0.5) == []
    assert share_shifts({"a": [0.0] * 12}, min_shift=0.05, min_tau=0.5) == []


# ------------------------------------------------------------------ the file


@pytest.fixture
async def model() -> SemanticModel:
    return await YamlSemanticStore(REPO / "semantic" / "model").load()


async def test_the_shipped_detectors_fit_the_seed_model(model: SemanticModel) -> None:
    version, specs = load_growth(REPO / "insights" / "growth.yaml")
    assert version.startswith("v1@")
    assert {s.type for s in specs} == {"peer", "affinity", "cohort", "channel"}
    assert {s.id: fit(s, model, max_rows=1000) for s in specs} == {s.id: [] for s in specs}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("version: 1\ndetectors: [{id: x, type: nope}]", "malformed"),
        ("version: [", "isn't valid YAML"),
        (
            "version: 1\ndetectors:\n"
            + "  - {id: a, type: channel, title: t, domain: d, metric: m.x, channel: m.c,"
            " time: m.t}\n" * 2,
            "used more than once: a",
        ),
        (
            "version: 1\ndetectors:\n  - {id: a, type: peer, title: t, domain: d, metric: m.x,"
            " per: m.y, peers: m.c, time: m.t, good: up, benchmark: 0.5,"
            " window: {kind: relative, unit: day, count: 30}}",
            "benchmark",
        ),
    ],
)
def test_bad_files_are_refused(tmp_path: Path, text: str, message: str) -> None:
    path = tmp_path / "growth.yaml"
    path.write_text(text)
    with pytest.raises(GrowthError, match=message):
        load_growth(path)
    with pytest.raises(GrowthError, match="can't be read"):
        load_growth(tmp_path / "missing.yaml")


SPEC = TypeAdapter(GrowthSpec)
PEER: dict[str, Any] = {
    "id": "city-order-value",
    "type": "peer",
    "title": "Revenue per order",
    "domain": "sales",
    "metric": "orders.revenue",
    "per": "orders.order_count",
    "peers": "customers.city",
    "time": "orders.order_date",
    "window": {"kind": "relative", "unit": "day", "count": 90},
    "good": "up",
    "impact": {"basis": "Revenue at the top quarter's rate."},
}


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"metric": "orders.avg_order_value", "impact": None}, "must be a sum or count"),
        (
            {"metric": "orders.order_count", "per": "orders.cancelled_orders"},
            "isn't a money metric",
        ),
        ({"peers": "orders.ordered_at"}, "is a time"),
        ({"peers": "customers.nope"}, "no dimension customers.nope"),
        ({"peers": "orders.order_date"}, "the time dimension goes in `time`"),
    ],
)
def test_detectors_that_dont_fit_are_named(
    model: SemanticModel, changes: dict[str, Any], message: str
) -> None:
    spec = SPEC.validate_python(PEER | changes)
    assert any(message in p for p in fit(spec, model, max_rows=1000))


# ------------------------------------------------------------------ the engine


def rows(data: list[dict[str, Any]]) -> RuleRows:
    keys = list(data[0]) if data else []
    return RuleRows(
        keys=keys,
        result=QueryResult(
            columns=tuple(ResultColumn(name=k, native_type="x") for k in keys),
            rows=tuple(tuple(r[k] for k in keys) for r in data),
            truncated=False,
            elapsed_ms=1,
        ),
    )


class Runner:
    def __init__(self, answer: Callable[[QueryIR], RuleRows] | Exception) -> None:
        self.answer = answer
        self.asked: list[QueryIR] = []

    async def run(self, ir: QueryIR) -> RuleRows:
        self.asked.append(ir)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer(ir)


class Rig:
    def __init__(self, specs: list[dict[str, Any]], answer: Any) -> None:
        self.clock = FakeClock(NOW)
        self.service = InsightsService(
            InMemoryFindingStore(),
            InMemoryAuditLog(),
            self.clock,
            currency="INR",
            half_life_h=HALF_LIFE_H,
        )
        self.runner = Runner(answer)
        self.detector = GrowthDetector(
            [SPEC.validate_python(s) for s in specs],
            "v1@test",
            self.runner,
            self.service,
            self.clock,
            today=lambda: TODAY,
            currency="INR",
            max_rows=1000,
        )

    async def run(self, model: SemanticModel) -> Any:
        return await self.detector.run(model)

    async def findings(self) -> Any:
        return (await self.service.inbox(FindingQuery())).items


def peer_rows(_: QueryIR) -> RuleRows:
    rates = dict(zip(CITIES, noisy(8, 1000, 30, seed=1), strict=True)) | {"Pune": 600.0}
    return rows(
        [
            {"customers.city": c, "orders.revenue": r * 200, "orders.order_count": 200}
            for c, r in rates.items()
        ]
        + [{"customers.city": None, "orders.revenue": 1000.0, "orders.order_count": 1}]
    )


async def test_a_lagging_peer_becomes_a_finding(model: SemanticModel) -> None:
    rig = Rig([PEER], peer_rows)
    (outcome,) = await rig.run(model)
    assert (outcome.status, outcome.findings) == ("found", 1)
    (f,) = await rig.findings()
    assert f.kind is FindingKind.GROWTH_OPPORTUNITY
    assert f.title == "Pune lags its peers on revenue per order"
    assert f.segment == {"customers.city": "Pune"}
    assert f.key == "city-order-value|Pune"
    assert f.detector == "growth"
    assert f.detector_version == "peer:city-order-value@v1@test"
    assert f.impact is not None
    assert f.impact.currency == "INR"
    (e,) = f.evidence
    assert e.observed == pytest.approx(600)
    assert e.sample_size == 200
    assert e.ir.metrics == ("orders.revenue", "orders.order_count")
    assert [(x.member, x.values) for x in e.ir.filters] == [("customers.city", ("Pune",))]
    assert e.ir.time is not None
    assert (e.ir.time.period.start, e.ir.time.period.end) == (date(2026, 9, 5), date(2026, 12, 3))
    assert f.summary.startswith("Pune's revenue per order was 600 (order count 200), against 1,0")
    assert "for the top 25% of city peers" in f.summary
    await rig.run(model)  # found again: the same finding
    (again,) = await rig.findings()
    assert (again.id, again.times_seen) == (f.id, 2)


AFFINITY: dict[str, Any] = {
    "id": "category-baskets",
    "type": "affinity",
    "title": "Categories bought together",
    "domain": "sales",
    "basket": "items.sales_order_id",
    "item": "items.item_category",
    "count": "items.line_count",
    "time": "items.created_at",
    "window": {"kind": "relative", "unit": "day", "count": 90},
}


async def test_a_basket_pair_becomes_a_finding(model: SemanticModel) -> None:
    lines = [
        {"items.sales_order_id": f"o{k}", "items.item_category": item, "items.line_count": 1}
        for k, items in baskets_with_a_planted_pair().items()
        for item in sorted(items)
    ]
    rig = Rig([AFFINITY], lambda _: rows(lines))
    (outcome,) = await rig.run(model)
    assert outcome.findings == 1
    (f,) = await rig.findings()
    assert f.title.endswith("3.0x as often as others")
    assert f.key == "category-baskets|A|B"
    (e,) = f.evidence
    assert (e.observed, e.expected, e.sample_size) == (30, pytest.approx(10), 200)
    assert e.ir.filters[-1].values == ("A", "B") or e.ir.filters[-1].values == ("B", "A")
    assert "baskets with" in f.summary


COHORT: dict[str, Any] = {
    "id": "customer-cohorts",
    "type": "cohort",
    "title": "Orders per customer",
    "domain": "sales",
    "cohort": "customers.registered_at",
    "size": "customers.customer_count",
    "metric": "orders.order_count",
    "time": "orders.order_date",
}
MONTHS = [date(2025, 12, 1)] + [date(2026, m, 1) for m in range(1, 12)]  # the 12 before today's


def cohort_rows(ir: QueryIR) -> RuleRows:
    if ir.metrics == ("customers.customer_count",):
        return rows(
            [
                {
                    "customers.registered_at.month": f"{m}T00:00:00.000",
                    "customers.customer_count": 100,
                }
                for m in MONTHS
            ]
        )
    per_customer = (1.0, 0.6, 0.4)
    data = []
    wobble = noisy(12, 0, 3, seed=7)
    for c, joined in enumerate(MONTHS):
        for age, rate in enumerate(per_customer):
            if c + age >= len(MONTHS):
                break
            orders = rate * 100 + wobble[c]
            if c == len(MONTHS) - 1:
                orders = 180  # November's customers order far more in their first month
            data.append(
                {
                    "customers.registered_at": joined.replace(day=15).isoformat(),
                    "orders.order_date.month": f"{MONTHS[c + age]}T00:00:00.000",
                    "orders.order_count": orders,
                }
            )
    return rows(data)


async def test_a_cohort_ahead_becomes_a_finding(model: SemanticModel) -> None:
    rig = Rig([COHORT], cohort_rows)
    (outcome,) = await rig.run(model)
    assert (outcome.status, outcome.findings) == ("found", 1)
    (f,) = await rig.findings()
    assert f.title == (
        "Customers who joined in November 2026 are ahead of earlier cohorts on orders per customer"
    )
    assert f.key == "customer-cohorts|2026-11-01|age0"
    assert f.impact is None  # ahead: something to keep, not a gap to close
    (e,) = f.evidence
    assert e.observed == pytest.approx(1.8)
    assert e.expected == pytest.approx(1.0, abs=0.04)
    assert e.sample_size == 100
    assert e.ir.filters[0].values == ("2026-11-01", "2026-11-30")
    assert e.ir.time is not None
    assert e.ir.time.period.start == date(2026, 11, 1)


CHANNEL: dict[str, Any] = {
    "id": "shipment-channels",
    "type": "channel",
    "title": "Shipments",
    "domain": "operations",
    "metric": "shipments.shipment_count",
    "channel": "shipments.channel",
    "time": "orders.order_date",
}


def channel_rows(ir: QueryIR) -> RuleRows:
    from harness.insights import periods

    starts = periods(date(2026, 9, 7), date(2026, 11, 29), ir.time.granularity)  # type: ignore[union-attr, arg-type]
    data = []
    for i, week in enumerate(starts):
        for channel, value in (("app", 400 + 25 * i), ("web", 600 - 25 * i), (None, 0)):
            if value:
                data.append(
                    {
                        "shipments.channel": channel,
                        "orders.order_date.week": f"{week}T00:00:00.000",
                        "shipments.shipment_count": value,
                    }
                )
    return rows(data)


async def test_channel_shifts_become_findings(model: SemanticModel) -> None:
    rig = Rig([CHANNEL], channel_rows)
    (outcome,) = await rig.run(model)
    assert outcome.findings == 2
    by = {f.segment["shipments.channel"]: f for f in await rig.findings()}
    assert by["app"].title == "app's share of shipments rose from 40% to 68% over 12 weeks"
    assert by["web"].title.startswith("web's share of shipments fell")
    assert by["app"].confidence == 0.99  # perfectly steady
    assert by["app"].key == "shipment-channels|app"
    (e,) = by["app"].evidence
    assert (e.expected, e.sample_size) == (pytest.approx(0.4), 12)


async def test_unfit_and_failing_detectors(model: SemanticModel) -> None:
    unfit = PEER | {"id": "broken", "peers": "customers.nope"}
    rig = Rig([unfit, CHANNEL], QueryFailedError("the source is down"))
    skipped, failed = await rig.run(model)
    assert (skipped.status, failed.status) == ("skipped", "failed")
    assert "customers.nope" in skipped.message
    assert failed.message == "the source is down"
    assert await rig.findings() == ()
