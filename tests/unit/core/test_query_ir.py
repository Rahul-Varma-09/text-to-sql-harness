"""QueryIR shape validation. Member checks against the semantic model: tests/unit/query."""

from datetime import date
from typing import Any

import pytest
from pydantic import ValidationError

from harness.core import (
    AbsoluteRange,
    Filter,
    FilterOp,
    Granularity,
    QueryIR,
    RelativeRange,
    SortDirection,
)

REVENUE_BY_CITY: dict[str, Any] = {
    "metrics": ["orders.revenue"],
    "dimensions": ["stores.city"],
    "filters": [{"member": "stores.region", "op": "equals", "values": ["West"]}],
    "time": {
        "dimension": "orders.ordered_at",
        "period": {"kind": "relative", "unit": "month", "count": 1},
        "granularity": "week",
    },
    "order_by": [{"member": "orders.revenue"}],
    "limit": 10,
}


def _ir(**changes: Any) -> dict[str, Any]:
    return REVENUE_BY_CITY | changes


def test_full_ir_parses_from_llm_style_json() -> None:
    ir = QueryIR.model_validate(REVENUE_BY_CITY)
    assert ir.version == 1
    assert ir.time is not None
    assert isinstance(ir.time.period, RelativeRange)
    assert ir.time.period.unit is Granularity.MONTH
    assert ir.order_by[0].direction is SortDirection.DESC
    assert ir.selected() == {"orders.revenue", "stores.city", "orders.ordered_at"}
    assert ir.members() == ir.selected() | {"stores.region"}


def test_json_round_trip() -> None:
    ir = QueryIR.model_validate(REVENUE_BY_CITY)
    assert QueryIR.model_validate_json(ir.model_dump_json()) == ir


def test_minimal_ir() -> None:
    assert QueryIR(metrics=("orders.count",)).limit is None


def test_absolute_period() -> None:
    period = {"kind": "absolute", "start": "2026-04-01", "end": "2026-06-30"}
    time = {"dimension": "orders.ordered_at", "period": period}
    ir = QueryIR.model_validate(_ir(time=time))
    assert ir.time is not None
    assert ir.time.period == AbsoluteRange(start=date(2026, 4, 1), end=date(2026, 6, 30))


def test_json_schema_is_available_for_structured_output() -> None:
    schema = QueryIR.model_json_schema()
    assert set(schema["properties"]) >= {"metrics", "dimensions", "filters", "time", "limit"}
    assert schema["additionalProperties"] is False


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"metrics": [], "dimensions": []}, "at least one metric or dimension"),
        ({"metrics": ["orders.revenue", "orders.revenue"]}, "duplicate metrics"),
        ({"dimensions": ["stores.city", "stores.city"]}, "duplicate dimensions"),
        ({"dimensions": ["orders.revenue"]}, "both metric and dimension"),
        ({"dimensions": ["orders.ordered_at"]}, "time dimension goes in `time`"),
        ({"order_by": [{"member": "stores.region"}]}, "order_by members must be selected"),
        ({"limit": 0}, "greater than 0"),
        ({"version": 2}, "version"),
        ({"metrics": ["revenue"]}, "pattern"),
        ({"metrics": ["Orders.Revenue"]}, "pattern"),
        ({"metrics": ["orders.revenue; drop table x"]}, "pattern"),
        ({"sql": "select 1"}, "Extra inputs are not permitted"),
    ],
)
def test_invalid_ir_is_rejected(changes: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        QueryIR.model_validate(_ir(**changes))


@pytest.mark.parametrize(
    ("op", "values", "ok"),
    [
        (FilterOp.EQUALS, ("Pune",), True),
        (FilterOp.EQUALS, (), False),
        (FilterOp.EQUALS, ("a", "b"), False),
        (FilterOp.IN, ("a", "b", "c"), True),
        (FilterOp.IN, (), False),
        (FilterOp.BETWEEN, (1, 10), True),
        (FilterOp.BETWEEN, (1,), False),
        (FilterOp.IS_SET, (), True),
        (FilterOp.IS_NOT_SET, ("x",), False),
    ],
)
def test_filter_arity(op: FilterOp, values: tuple[str | int, ...], ok: bool) -> None:
    if ok:
        Filter(member="stores.city", op=op, values=values)
    else:
        with pytest.raises(ValidationError, match="value"):
            Filter(member="stores.city", op=op, values=values)


@pytest.mark.parametrize(
    "period",
    [
        {"kind": "absolute", "start": "2026-06-30", "end": "2026-04-01"},
        {"kind": "relative", "unit": "fortnight", "count": 1},
        {"kind": "relative", "unit": "day", "count": 0},
        {"kind": "rolling", "unit": "day", "count": 7},
    ],
)
def test_invalid_periods(period: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        QueryIR.model_validate(_ir(time={"dimension": "orders.ordered_at", "period": period}))


def test_ir_is_immutable() -> None:
    ir = QueryIR(metrics=("orders.count",))
    with pytest.raises(ValidationError, match="frozen"):
        ir.limit = 5  # type: ignore[misc]
