"""Contribution analysis (P7.4): known decompositions, then the explainer over a small
in-memory order table with planted drivers."""

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from harness.core import (
    AbsoluteRange,
    Aggregation,
    Dimension,
    DimensionType,
    Entity,
    Filter,
    FilterOp,
    Metric,
    QueryIR,
    QueryResult,
    ResultColumn,
    SemanticModel,
)
from harness.insights import (
    ChangeExplainer,
    ChangeRequest,
    ExplainError,
    RatioCell,
    RuleRows,
    concentration,
    split_additive,
    split_ratio,
)
from harness.query import resolve_period
from harness.semantic import YamlSemanticStore

REPO = Path(__file__).resolve().parents[3]
TODAY = date(2026, 12, 4)  # a Friday
LAST_WEEK = (date(2026, 11, 23), date(2026, 11, 29))
WEEK_BEFORE = (date(2026, 11, 16), date(2026, 11, 22))


# ------------------------------------------------------------------ the split


def test_additive_contributions_are_each_segments_change() -> None:
    parts = {p.key: p for p in split_additive({"A": (100, 150), "B": (200, 180), "C": (0, 30)})}
    assert {k: p.change for k, p in parts.items()} == {"A": 50, "B": -20, "C": 30}
    assert sum(p.change for p in parts.values()) == 60  # the total's change
    assert parts["A"].baseline_share == pytest.approx(1 / 3)
    assert parts["C"].current_share == pytest.approx(30 / 360)
    assert parts["B"].expected == pytest.approx(40)  # 2/3 of the baseline, 2/3 of +60


def test_a_pure_mix_shift_has_no_rate_part() -> None:
    # rates stay put; orders move toward the segment that cancels less
    parts = {
        p.key: p
        for p in split_ratio(
            {"A": RatioCell(w0=50, r0=0.1, w1=80, r1=0.1), "B": RatioCell(50, 0.3, 20, 0.3)}
        )
    }
    assert parts["A"].mix == pytest.approx(-0.03)  # (0.8 - 0.5) x (0.1 - 0.2)
    assert parts["B"].mix == pytest.approx(-0.03)  # (0.2 - 0.5) x (0.3 - 0.2)
    assert {p.rate for p in parts.values()} == {0.0}
    assert sum(p.change for p in parts.values()) == pytest.approx(0.14 - 0.2)


def test_a_pure_rate_move_has_no_mix_part() -> None:
    parts = split_ratio({"A": RatioCell(50, 0.1, 50, 0.2), "B": RatioCell(50, 0.3, 50, 0.3)})
    assert [p.mix for p in parts] == [0.0, 0.0]
    assert [p.rate for p in parts] == pytest.approx([0.05, 0.0])  # half the weight x +0.1


def test_a_known_mix_and_rate_decomposition() -> None:
    # A: 100 orders at 10% -> 300 at 20%; B: 100 at 30% -> 100 at 30%
    parts = {
        p.key: p
        for p in split_ratio(
            {"A": RatioCell(100, 0.1, 300, 0.2), "B": RatioCell(100, 0.3, 100, 0.3)}
        )
    }
    r0, r1 = 0.2, (300 * 0.2 + 100 * 0.3) / 400  # 0.225
    assert parts["A"].mix == pytest.approx((0.75 - 0.5) * (0.1 - 0.2))
    assert parts["A"].rate == pytest.approx(0.75 * 0.1)
    assert parts["B"].mix == pytest.approx((0.25 - 0.5) * (0.3 - 0.2))
    assert parts["B"].rate == 0
    assert sum(p.change for p in parts.values()) == pytest.approx(r1 - r0)


def test_new_and_gone_segments_still_add_up() -> None:
    parts = {
        p.key: p
        for p in split_ratio(
            {
                "kept": RatioCell(100, 0.2, 100, 0.2),
                "gone": RatioCell(100, 0.4, 0, None),
                "new": RatioCell(0, None, 100, 0.1),
            }
        )
    }
    assert parts["gone"].rate == 0
    assert parts["gone"].current is None
    assert parts["new"].mix == 0
    assert parts["new"].baseline is None  # baseline rate taken as R0
    assert sum(p.change for p in parts.values()) == pytest.approx(0.15 - 0.3)


cells = st.builds(
    RatioCell,
    w0=st.integers(0, 1000).map(float),
    r0=st.floats(0, 1),
    w1=st.integers(0, 1000).map(float),
    r1=st.floats(0, 1),
)


@settings(derandomize=True, database=None, max_examples=200)
@given(st.dictionaries(st.text("abcdef", min_size=1, max_size=2), cells, min_size=1, max_size=8))
def test_mix_and_rate_always_sum_to_the_rate_change(rows: dict[str, RatioCell]) -> None:
    w0, w1 = sum(c.w0 for c in rows.values()), sum(c.w1 for c in rows.values())
    if not w0 or not w1:
        return
    r0 = sum(c.w0 * (c.r0 or 0) for c in rows.values()) / w0
    r1 = sum(c.w1 * (c.r1 or 0) for c in rows.values()) / w1
    parts = split_ratio(rows)
    assert sum(p.change for p in parts) == pytest.approx(r1 - r0, abs=1e-9)
    assert all(p.change == pytest.approx(p.mix + p.rate) for p in parts)


def test_an_even_move_explains_nothing_and_a_lone_one_explains_most() -> None:
    even = split_additive({"A": (100, 90), "B": (300, 270), "C": (600, 540)})  # all -10%
    assert concentration(even) == pytest.approx(0)
    lone = split_additive({"A": (100, 40), "B": (300, 300), "C": (600, 600)})  # only A
    assert concentration(lone) == pytest.approx(0.9)  # 1 - A's 10% share
    assert concentration(split_additive({"A": (5, 5)})) == 0  # nothing moved


def test_offsetting_moves_are_concentrated_even_when_the_total_is_flat() -> None:
    parts = split_additive({"A": (100, 150), "B": (100, 50)})
    assert sum(p.change for p in parts) == 0
    assert concentration(parts) == pytest.approx(0.5)


# ------------------------------------------------------------------ a small order table


PAYMENTS = ("UPI", "Card", "COD")
STATUSES = ("delivered", "shipped", "placed")


def orders(
    start: date,
    *,
    amount: dict[str, float] | None = None,
    per_day: dict[str, int] | None = None,
    cancel_every: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """A week of orders: every day, ``per_day[payment]`` orders per status, each of
    ``amount[payment]``; every ``cancel_every[payment]``-th order of a payment is cancelled."""
    amount = {"UPI": 500, "Card": 800, "COD": 300} | (amount or {})
    per_day = {"UPI": 4, "Card": 2, "COD": 2} | (per_day or {})
    cancel_every = {"UPI": 10, "Card": 10, "COD": 3} | (cancel_every or {})
    rows, seen = [], dict.fromkeys(PAYMENTS, 0)
    for day in range(7):
        for payment in PAYMENTS:
            for status in STATUSES:
                for _ in range(per_day[payment]):
                    seen[payment] += 1
                    rows.append(
                        {
                            "order_date": start + timedelta(days=day),
                            "payment_method": payment,
                            "order_status": status,
                            "total_amount": amount[payment],
                            "discount_amount": 0.0,
                            "order_value": amount[payment],
                            "is_cancelled": int(seen[payment] % cancel_every[payment] == 0),
                        }
                    )
    return rows


class Warehouse:
    """Runs a QueryIR over in-memory records the way the semantic layer defines it."""

    def __init__(self, model: SemanticModel, records: list[dict[str, Any]], cap: int = 1000):
        self.model, self.records, self.cap = model, records, cap
        self.asked: list[QueryIR] = []

    def _column(self, ref: str) -> str:
        member = self.model.resolve(ref)
        assert isinstance(member, Dimension)
        return member.column

    @staticmethod
    def _matches(value: Any, op: FilterOp, values: tuple[Any, ...]) -> bool:
        match op:
            case FilterOp.EQUALS:
                return value in values
            case FilterOp.NOT_EQUALS:
                return value not in values
            case FilterOp.IS_NOT_SET:
                return value is None
        raise AssertionError(op)

    async def run(self, ir: QueryIR) -> RuleRows:
        self.asked.append(ir)
        assert ir.time is not None
        start, end = resolve_period(ir.time.period, TODAY)
        time_col = self._column(ir.time.dimension)
        kept = [
            r
            for r in self.records
            if start <= r[time_col] <= end
            and all(self._matches(r[self._column(f.member)], f.op, f.values) for f in ir.filters)
        ]
        groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        for r in kept:
            groups.setdefault(tuple(r[self._column(d)] for d in ir.dimensions), []).append(r)
        if not ir.dimensions:
            groups.setdefault((), [])
        rows = [
            (*key, *(self._aggregate(m, members) for m in ir.metrics))
            for key, members in sorted(groups.items(), key=lambda kv: str(kv[0]))
        ]
        keys = (*ir.dimensions, *ir.metrics)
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
            rows = [r for r in rows if self._matches(r[dim.column], f.op, f.values)]
        values = [r[metric.column] for r in rows] if metric.column else [1] * len(rows)
        match metric.aggregation:
            case Aggregation.COUNT:
                return len(rows)
            case Aggregation.SUM:
                return sum(values) if values else None
            case Aggregation.AVG:
                return sum(values) / len(values) if values else None
        raise AssertionError(metric.aggregation)


@pytest.fixture
async def model() -> SemanticModel:
    return await YamlSemanticStore(REPO / "semantic" / "model").load()


def request(**changes: Any) -> ChangeRequest:
    fields: dict[str, Any] = {
        "metric": "orders.revenue",
        "time": "orders.order_date",
        "current": {"kind": "relative", "unit": "week", "count": 1},
        "dimensions": ["orders.order_status", "orders.payment_method"],
    }
    return ChangeRequest.model_validate(fields | changes)


EXPLAINER = ChangeExplainer(today=lambda: TODAY, max_rows=1000)


async def explain(
    model: SemanticModel, records: list[dict[str, Any]], cap: int = 1000, **changes: Any
) -> tuple[Any, Warehouse]:
    warehouse = Warehouse(model, records, cap)
    return await EXPLAINER.explain(request(**changes), model, warehouse), warehouse


# ------------------------------------------------------------------ the explainer


async def test_a_planted_drop_is_traced_to_its_segment(model: SemanticModel) -> None:
    records = orders(WEEK_BEFORE[0]) + orders(LAST_WEEK[0], amount={"UPI": 300})
    e, warehouse = await explain(model, records)
    # UPI: 4 per status per day x 3 statuses x 7 days = 84 orders, 200 less each
    assert (e.baseline, e.current) == (88_200, 71_400)  # UPI 42,000, Card 33,600, COD 12,600
    assert e.change == -16_800
    assert e.change_pct == pytest.approx(-16_800 / 88_200)
    assert e.kind == "additive"
    first, second = e.breakdowns
    assert first.dimension == "orders.payment_method"  # where the change sits
    assert first.score == pytest.approx(1 - 42_000 / 88_200)  # 1 - UPI's baseline share
    top = first.segments[0]
    assert (top.label, top.change, top.share) == ("UPI", -16_800, 1.0)
    assert (top.baseline, top.current) == (42_000, 25_200)
    assert second.dimension == "orders.order_status"  # every status fell alike
    assert second.score == pytest.approx(0)
    assert [s.change for s in second.segments] == [-5_600] * 3
    for b in e.breakdowns:
        assert b.residual == 0
        assert b.other == 0
        assert b.others == 0
        assert sum(s.change for s in b.segments) == e.change
    assert len(e.evidence) == len(warehouse.asked) == 6  # totals and 2 dimensions, 2 periods each
    periods = {(q.time.period.start, q.time.period.end) for q in e.evidence if q.time}
    assert periods == {LAST_WEEK, WEEK_BEFORE}
    assert "Revenue fell by 16,800 (-19.0%)" in e.summary
    assert "By payment method: UPI -16,800 (100% of the change)" in e.summary


async def test_top_lists_the_largest_and_sums_the_rest(model: SemanticModel) -> None:
    records = orders(WEEK_BEFORE[0]) + orders(LAST_WEEK[0], amount={"UPI": 300, "COD": 350})
    e, _ = await explain(model, records, top=1, dimensions=["orders.payment_method"])
    (b,) = e.breakdowns
    assert [s.label for s in b.segments] == ["UPI"]
    assert (b.other, b.others) == (2_100, 2)  # COD +50 x 42; Card unchanged
    assert b.segments[0].change + b.other == e.change


async def test_a_mix_shift_in_a_ratio(model: SemanticModel) -> None:
    # cancellations per order; COD (1 in 3 cancelled) doubles its volume, rates don't move
    records = orders(WEEK_BEFORE[0]) + orders(LAST_WEEK[0], per_day={"COD": 4})
    e, _ = await explain(
        model,
        records,
        metric="orders.cancelled_orders",
        per="orders.order_count",
        dimensions=["orders.payment_method"],
    )
    (b,) = e.breakdowns
    assert e.kind == "ratio"
    assert e.baseline == pytest.approx(
        (8 + 4 + 14) / 168
    )  # UPI 8 of 84, Card 4 of 42, COD 14 of 42
    assert e.current == pytest.approx((8 + 4 + 28) / 210)
    assert b.mix == pytest.approx(e.change)  # all of it is the mix
    assert b.rate == 0
    cod = next(s for s in b.segments if s.label == "COD")
    assert cod.baseline_share == pytest.approx(0.25)
    assert cod.current_share == pytest.approx(0.4)
    assert cod.mix > 0
    assert b.residual == 0
    assert "All of it is the mix between segments shifting" in e.summary


async def test_an_average_uses_its_count_as_the_weight(model: SemanticModel) -> None:
    records = orders(WEEK_BEFORE[0]) + orders(LAST_WEEK[0], amount={"Card": 1100})
    e, warehouse = await explain(
        model, records, metric="orders.avg_order_value", dimensions=["orders.payment_method"]
    )
    assert e.weight == "orders.order_count"
    assert warehouse.asked[0].metrics == ("orders.avg_order_value", "orders.order_count")
    (b,) = e.breakdowns
    assert e.change == pytest.approx(42 * 300 / 168)  # Card's 42 orders up 300 each
    card = b.segments[0]
    assert card.label == "Card"
    assert card.rate == pytest.approx(e.change)
    assert b.mix == 0  # noise below 1e-9 of the change is shown as 0
    assert b.residual == 0
    assert "All of it is segments' own rates moving" in e.summary


async def test_a_cut_result_reports_the_residual(model: SemanticModel) -> None:
    records = orders(WEEK_BEFORE[0]) + orders(LAST_WEEK[0], amount={"UPI": 300})
    e, _ = await explain(model, records, cap=2, dimensions=["orders.payment_method"])
    (b,) = e.breakdowns
    assert b.truncated
    assert b.residual == pytest.approx(-16_800)  # UPI sorted last, cut off
    assert e.change == -16_800  # the total comes from its own query
    assert "cut at the row cap" in " ".join(e.notes)
    assert "-16,800 of the change isn't in any payment method segment" in e.notes


async def test_offsetting_moves_are_named_without_shares(model: SemanticModel) -> None:
    # UPI loses 16,800, Card gains 16,800 + 840: the net is small, the moves are not
    records = orders(WEEK_BEFORE[0]) + orders(LAST_WEEK[0], amount={"UPI": 300, "Card": 1220})
    e, _ = await explain(model, records, dimensions=["orders.payment_method"])
    assert e.change == 840
    assert "where larger moves offset each other: Card +17,640, UPI -16,800." in e.summary
    assert "of the change" not in e.summary


async def test_a_flat_total_still_names_the_moves(model: SemanticModel) -> None:
    records = orders(WEEK_BEFORE[0]) + orders(LAST_WEEK[0], amount={"UPI": 300, "Card": 1200})
    e, _ = await explain(model, records, dimensions=["orders.payment_method"])
    assert e.change == 0
    assert "didn't change" in e.summary
    assert "Card +16,800, UPI -16,800" in e.summary


async def test_filters_apply_to_every_query(model: SemanticModel) -> None:
    records = orders(WEEK_BEFORE[0]) + orders(LAST_WEEK[0], amount={"UPI": 300})
    status = Filter(member="orders.order_status", op=FilterOp.EQUALS, values=("delivered",))
    e, warehouse = await explain(
        model, records, filters=[status], dimensions=["orders.payment_method"]
    )
    assert e.change == -16_800 / 3
    assert all(q.filters == (status,) for q in warehouse.asked)


async def test_no_data_in_the_current_period(model: SemanticModel) -> None:
    e, _ = await explain(
        model,
        orders(WEEK_BEFORE[0]),
        metric="orders.cancelled_orders",
        per="orders.order_count",
    )
    assert e.change is None
    assert e.current is None
    assert e.breakdowns == ()
    assert "the current period has no data" in e.notes
    assert "can't be compared" in e.summary


async def test_an_additive_metric_with_no_rows_is_zero(model: SemanticModel) -> None:
    e, _ = await explain(model, orders(WEEK_BEFORE[0]), dimensions=["orders.payment_method"])
    assert (e.current, e.change, e.change_pct) == (0, -88_200, -1)
    assert e.breakdowns[0].segments[0].current == 0


# ------------------------------------------------------------------ periods


@pytest.mark.parametrize(
    ("current", "changes", "baseline"),
    [
        ({"kind": "relative", "unit": "week", "count": 1}, {}, WEEK_BEFORE),
        (
            {"kind": "relative", "unit": "month", "count": 1},
            {},
            (date(2026, 10, 1), date(2026, 10, 31)),  # whole months, not 30 days
        ),
        (
            {"kind": "relative", "unit": "week", "count": 2},
            {},
            (date(2026, 11, 2), date(2026, 11, 15)),
        ),
        (
            {"kind": "relative", "unit": "month", "count": 1, "include_current": True},
            {},
            (date(2026, 11, 27), date(2026, 11, 30)),  # the 4 days so far, the 4 before
        ),
        (
            {"kind": "absolute", "start": "2026-11-10", "end": "2026-11-19"},
            {},
            (date(2026, 10, 31), date(2026, 11, 9)),
        ),
        (
            {"kind": "absolute", "start": "2028-02-29", "end": "2028-03-31"},
            {"versus": "year_ago"},
            (date(2027, 2, 28), date(2027, 3, 31)),
        ),
        (
            {"kind": "relative", "unit": "week", "count": 1},
            {"baseline": {"kind": "absolute", "start": "2026-01-05", "end": "2026-01-11"}},
            (date(2026, 1, 5), date(2026, 1, 11)),
        ),
    ],
)
def test_the_baseline_period(
    current: dict[str, Any], changes: dict[str, Any], baseline: tuple[date, date]
) -> None:
    b, _ = EXPLAINER.periods(request(current=current, **changes))
    assert (b.start, b.end) == baseline


def test_the_current_period_is_resolved_to_dates() -> None:
    _, c = EXPLAINER.periods(request())
    assert c == AbsoluteRange(start=LAST_WEEK[0], end=LAST_WEEK[1])


# ------------------------------------------------------------------ refusals


def tiny_model() -> SemanticModel:
    return SemanticModel(
        entities=(
            Entity(
                name="trips",
                source="dw",
                table="silver.trips",
                domain="ops",
                primary_key="trip_id",
                dimensions=(
                    Dimension(name="city", column="city", type=DimensionType.STRING),
                    Dimension(name="day", column="day", type=DimensionType.TIME),
                ),
                metrics=(
                    Metric(name="drivers", aggregation=Aggregation.COUNT_DISTINCT, column="d"),
                    Metric(name="longest", aggregation=Aggregation.MAX, column="km"),
                    Metric(name="avg_km", aggregation=Aggregation.AVG, column="km"),
                    Metric(name="km", aggregation=Aggregation.SUM, column="km"),
                ),
            ),
        )
    )


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"metric": "trips.drivers"}, "count_distinct: its segments don't add up"),
        ({"metric": "trips.longest"}, "is a max"),
        ({"metric": "trips.nope"}, "isn't a metric"),
        ({"metric": "trips.avg_km"}, "no count with the same filters; name the weight"),
        ({"metric": "trips.avg_km", "weight": "trips.longest"}, "must be a sum or count"),
        ({"metric": "trips.km", "weight": "trips.km"}, "takes no weight"),
        ({"metric": "trips.km", "per": "trips.avg_km"}, "two sums or counts; trips.avg_km"),
        ({"metric": "trips.km", "per": "trips.city"}, "isn't a metric"),
        ({"dimensions": ["trips.day"]}, "is a time"),
        ({"dimensions": ["trips.km"]}, "isn't a dimension"),
    ],
)
def test_what_cant_be_split_is_refused(changes: dict[str, Any], message: str) -> None:
    fields = {"metric": "trips.km", "time": "trips.day", "dimensions": ["trips.city"]}
    with pytest.raises(ExplainError, match=message):
        EXPLAINER.shape(request(**fields | changes), tiny_model())


async def test_a_query_that_doesnt_fit_the_model_is_refused(model: SemanticModel) -> None:
    with pytest.raises(ExplainError, match=r"orders\.nope"):
        await explain(model, [], filters=[{"member": "orders.nope", "op": "is_set"}])


@pytest.mark.parametrize(
    "changes",
    [
        {"per": "orders.order_count", "weight": "orders.order_count"},
        {"dimensions": ["orders.payment_method", "orders.payment_method"]},
        {"dimensions": []},
        {"top": 0},
        {"surprise": 1},
    ],
)
def test_bad_requests_dont_validate(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        request(**changes)
