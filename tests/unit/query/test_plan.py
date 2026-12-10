"""P3.5 planner: relative periods to dates (exact cases and properties), today in the
configured zone, row limits, member types, and what it refuses."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from harness.core import (
    AbsoluteRange,
    DimensionType,
    FakeClock,
    Granularity,
    QueryIR,
    RelativeRange,
)
from harness.query import PlanError, Planner, period_start, resolve_period
from harness.semantic import YamlSemanticStore

REPO = Path(__file__).resolve().parents[3]
MODEL = asyncio.run(YamlSemanticStore(REPO / "semantic" / "model").load())
TODAY = date(2026, 12, 2)  # a Wednesday


@pytest.mark.parametrize(
    ("unit", "count", "current", "expected"),
    [
        ("day", 30, False, (date(2026, 11, 2), date(2026, 12, 1))),
        ("day", 1, True, (TODAY, TODAY)),
        ("week", 1, False, (date(2026, 11, 23), date(2026, 11, 29))),
        ("week", 2, True, (date(2026, 11, 23), TODAY)),
        ("month", 1, False, (date(2026, 11, 1), date(2026, 11, 30))),
        ("month", 1, True, (date(2026, 12, 1), TODAY)),
        ("month", 13, False, (date(2025, 11, 1), date(2026, 11, 30))),
        ("quarter", 1, False, (date(2026, 7, 1), date(2026, 9, 30))),
        ("quarter", 1, True, (date(2026, 10, 1), TODAY)),
        ("year", 1, False, (date(2025, 1, 1), date(2025, 12, 31))),
        ("year", 2, True, (date(2025, 1, 1), TODAY)),
    ],
)
def test_relative_periods(
    unit: str, count: int, current: bool, expected: tuple[date, date]
) -> None:
    period = RelativeRange(unit=Granularity(unit), count=count, include_current=current)
    assert resolve_period(period, TODAY) == expected


def test_absolute_periods_are_kept() -> None:
    period = AbsoluteRange(start=date(2026, 3, 1), end=date(2026, 3, 31))
    assert resolve_period(period, TODAY) == (date(2026, 3, 1), date(2026, 3, 31))


@given(
    today=st.dates(min_value=date(2001, 1, 1), max_value=date(2099, 12, 31)),
    unit=st.sampled_from(list(Granularity)),
    count=st.integers(min_value=1, max_value=40),
    current=st.booleans(),
)
def test_period_properties(today: date, unit: Granularity, count: int, current: bool) -> None:
    start, end = resolve_period(
        RelativeRange(unit=unit, count=count, include_current=current), today
    )
    assert start <= end
    assert start == period_start(start, unit)  # starts on a unit boundary
    this_unit = period_start(today, unit)
    if current:
        assert end == today
    else:
        assert end == this_unit - timedelta(days=1)  # ends just before the current unit
        assert period_start(end, unit) <= end
    # exactly `count` units: stepping back unit by unit from the end reaches the start
    first = period_start(end, unit)
    for _ in range(count - 1):
        first = period_start(first - timedelta(days=1), unit)
    assert first == start


def _planner(now: datetime, timezone: str = "UTC") -> Planner:
    return Planner({"dw_ch": "clickhouse"}, FakeClock(now), max_rows=100, timezone=timezone)


def test_today_is_in_the_configured_zone() -> None:
    late_utc = datetime(2026, 12, 1, 20, 0, tzinfo=UTC)  # already 2 Dec in India
    assert _planner(late_utc).today() == date(2026, 12, 1)
    assert _planner(late_utc, "Asia/Kolkata").today() == date(2026, 12, 2)


def test_a_plan_carries_everything_a_compiler_needs() -> None:
    ir = QueryIR.model_validate(
        {
            "metrics": ["orders.revenue"],
            "dimensions": ["customers.city"],
            "filters": [{"member": "orders.is_cancelled", "op": "equals", "values": [False]}],
            "time": {
                "dimension": "orders.order_date",
                "period": {"kind": "relative", "unit": "month", "count": 1},
                "granularity": "week",
            },
        }
    )
    plan = _planner(datetime(2026, 12, 2, 9, tzinfo=UTC), "Asia/Kolkata").plan(ir, MODEL)
    assert (plan.source_id, plan.source_engine, plan.timezone, plan.today) == (
        "dw_ch",
        "clickhouse",
        "Asia/Kolkata",
        TODAY,
    )
    assert {r: (m.kind, m.type, m.domain) for r, m in plan.members.items()} == {
        "orders.revenue": ("metric", None, "sales"),
        "customers.city": ("dimension", DimensionType.STRING, "sales"),
        "orders.is_cancelled": ("dimension", DimensionType.BOOLEAN, "sales"),
        "orders.order_date": ("dimension", DimensionType.TIME, "sales"),
    }
    assert plan.window is not None
    assert (plan.window.start, plan.window.end, plan.window.granularity) == (
        date(2026, 11, 1),
        date(2026, 11, 30),
        Granularity.WEEK,
    )


@pytest.mark.parametrize(
    ("limit", "expected"),
    [(None, (100, 101)), (20, (20, 20)), (500, (100, 100))],
)
def test_row_limits(limit: int | None, expected: tuple[int, int]) -> None:
    ir = QueryIR(metrics=("orders.revenue",), dimensions=("customers.city",), limit=limit)
    plan = _planner(datetime(2026, 12, 2, tzinfo=UTC)).plan(ir, MODEL)
    assert (plan.limit, plan.fetch_limit) == expected  # one over when none was asked for


def test_what_cannot_be_planned() -> None:
    planner = _planner(datetime(2026, 12, 2, tzinfo=UTC))
    with pytest.raises(PlanError, match="not a member"):
        planner.plan(QueryIR(metrics=("orders.sales",)), MODEL)
    with pytest.raises(PlanError, match="not configured"):
        Planner({}, FakeClock(datetime(2026, 12, 2, tzinfo=UTC)), max_rows=10, timezone="UTC").plan(
            QueryIR(metrics=("orders.revenue",)), MODEL
        )


def test_a_query_none_of_whose_entities_reaches_the_rest_is_asked_from_a_bridge() -> None:
    planner = _planner(datetime(2026, 12, 2, tzinfo=UTC))
    bridged = planner.plan(
        QueryIR(metrics=("orders.order_count",), dimensions=("vehicles.vehicle_type",)), MODEL
    )
    assert bridged.bridge == "shipments"
    assert bridged.join_paths == (("shipments", "orders"), ("shipments", "trips", "vehicles"))
    direct = planner.plan(
        QueryIR(metrics=("shipments.shipment_count",), dimensions=("vehicles.vehicle_type",)), MODEL
    )
    assert (direct.bridge, direct.join_paths) == (None, ())
    totals = planner.plan(QueryIR(metrics=("orders.revenue", "vehicles.vehicle_count")), MODEL)
    assert totals.bridge is None  # separate totals need no join


def test_metrics_grouped_by_an_entity_they_dont_reach_are_marked_repeated() -> None:
    planner = _planner(datetime(2026, 12, 2, tzinfo=UTC))
    by_status = planner.plan(
        QueryIR(metrics=("orders.order_count",), dimensions=("shipments.app_status",)), MODEL
    )
    assert (by_status.bridge, by_status.repeated) == (None, ("orders",))
    by_city = planner.plan(
        QueryIR(metrics=("orders.order_count",), dimensions=("customers.city",)), MODEL
    )
    assert by_city.repeated == ()
