"""P3.1: ``validate_ir`` against the starter semantic model. Example cases for every issue,
then property-based checks (Hypothesis) that it never crashes, always points at the right
place, and always catches what it must."""

import asyncio
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from harness.core import DimensionType, QueryIR
from harness.query import IRIssueCode, parse_ir, validate_ir
from testkit.semantic import load_starter

REPO = Path(__file__).resolve().parents[3]
MODEL = asyncio.run(load_starter())  # nothing certified: uncertified metrics draw a warning
MAX_ROWS = 10_000
METRICS = sorted(f"{e.name}.{m.name}" for e in MODEL.entities for m in e.metrics)
DIMENSIONS = {f"{e.name}.{d.name}": d.type for e in MODEL.entities for d in e.dimensions}
TIMES = sorted(r for r, t in DIMENSIONS.items() if t is DimensionType.TIME)
FAST = settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow])


def _check(ir: dict[str, Any]) -> list[tuple[str, str]]:
    """(code, path) of every error."""
    result = parse_ir(ir, MODEL, max_rows=MAX_ROWS)
    return [(i.code.value, i.path) for i in result.errors]


# ------------------------------------------------------------------ examples


def test_a_good_ir_passes_with_a_warning_for_uncertified_metrics() -> None:
    result = parse_ir(
        {
            "metrics": ["orders.revenue"],
            "dimensions": ["customers.city"],
            "filters": [{"member": "orders.order_status", "op": "in", "values": ["a", "b"]}],
            "time": {
                "dimension": "orders.order_date",
                "period": {"kind": "relative", "unit": "month", "count": 3},
                "granularity": "month",
            },
            "order_by": [{"member": "orders.revenue"}],
            "limit": 20,
        },
        MODEL,
        max_rows=MAX_ROWS,
    )
    assert result.ok
    assert [(i.code, i.severity) for i in result.issues] == [
        (IRIssueCode.UNCERTIFIED_METRIC, "warning")
    ]


@pytest.mark.parametrize(
    ("member", "suggested"),
    [
        ("orders.sales", "orders.revenue"),  # a synonym
        ("orders.gmv", "orders.gross_order_value"),  # a vocabulary term (GMV)
        ("orders.revnue", "orders.revenue"),  # a typo
        ("vehicles.fleet_size", "vehicles.vehicle_count"),
    ],
)
def test_unknown_metrics_come_with_what_was_meant(member: str, suggested: str) -> None:
    (issue,) = parse_ir({"metrics": [member]}, MODEL, max_rows=MAX_ROWS).errors
    assert (issue.code, issue.path, issue.member) == (
        IRIssueCode.UNKNOWN_MEMBER,
        "metrics[0]",
        member,
    )
    assert issue.suggestions[0] == suggested


def test_members_must_sit_where_they_belong() -> None:
    assert _check({"metrics": ["customers.city"]}) == [("not_a_metric", "metrics[0]")]
    assert _check({"dimensions": ["orders.revenue"]}) == [("not_a_dimension", "dimensions[0]")]
    bad_time: dict[str, Any] = {
        "metrics": ["orders.order_count"],
        "time": {
            "dimension": "orders.order_status",
            "period": {"kind": "relative", "unit": "day", "count": 7},
        },
    }
    (issue,) = parse_ir(bad_time, MODEL, max_rows=MAX_ROWS).errors
    assert (issue.code, issue.path) == (IRIssueCode.NOT_A_TIME_DIMENSION, "time.dimension")
    assert issue.suggestions == ("orders.order_date", "orders.ordered_at")  # same entity first


OP = ("operator_type", "filters[0].op")
VALUE = ("value_type", "filters[0].values[0]")


@pytest.mark.parametrize(
    ("member", "op", "value", "expected"),
    [
        ("customers.city", "gt", "Pune", OP),
        ("orders.is_cancelled", "in", True, OP),
        ("orders.revenue", "contains", "1", OP),
        ("customers.city", "equals", 5, VALUE),
        ("orders.order_date", "gte", "yesterday", VALUE),
        ("orders.is_cancelled", "equals", "false", VALUE),
        ("orders.revenue", "gt", "lots", VALUE),
        ("orders.nope", "equals", "x", ("unknown_member", "filters[0].member")),
    ],
)
def test_filters_must_fit_their_member(
    member: str, op: str, value: object, expected: tuple[str, str]
) -> None:
    filter_ = {"member": member, "op": op, "values": [value]}
    assert _check({"metrics": ["orders.order_count"], "filters": [filter_]}) == [expected]


@pytest.mark.parametrize(
    "filter_",
    [
        {"member": "customers.city", "op": "contains", "values": ["Pu"]},
        {"member": "orders.order_date", "op": "between", "values": ["2026-01-01", "2026-03-31"]},
        {"member": "orders.ordered_at", "op": "gte", "values": ["2026-01-01T09:30:00"]},
        {"member": "orders.is_cancelled", "op": "equals", "values": [False]},
        {"member": "orders.revenue", "op": "gt", "values": [1000.5]},  # a filter on the aggregate
        {"member": "customers.segment", "op": "is_set"},
    ],
)
def test_fitting_filters_pass(filter_: dict[str, Any]) -> None:
    assert (
        _check(
            {
                "metrics": ["orders.order_count"],
                "dimensions": ["customers.segment"],
                "filters": [filter_],
            }
        )
        == []
    )


@pytest.mark.parametrize(
    ("ir", "joinable"),
    [
        ({"metrics": ["shipments.shipment_count"], "dimensions": ["vehicles.vehicle_type"]}, True),
        ({"metrics": ["customers.customer_count"], "dimensions": ["shipments.app_status"]}, True),
        ({"metrics": ["orders.revenue", "vehicles.vehicle_count"]}, True),  # two separate totals
        # asked from a bridge (shipments; trips), which the planner hands Cube as join hints
        ({"metrics": ["orders.revenue"], "dimensions": ["vehicles.vehicle_type"]}, True),
        ({"metrics": ["vehicles.vehicle_count"], "dimensions": ["fulfilment_centres.city"]}, True),
        # no entity reaches both items and vehicles
        ({"metrics": ["items.line_count"], "dimensions": ["vehicles.vehicle_type"]}, False),
    ],
)
def test_joins_are_checked_the_way_cube_walks_them(ir: dict[str, Any], joinable: bool) -> None:
    """These cases were run against Cube on the seed: it accepts exactly the joinable ones
    (a bridged one with ``joinHints``)."""
    errors = parse_ir(ir, MODEL, max_rows=MAX_ROWS).errors
    assert (not errors) is joinable
    if not joinable:
        (issue,) = errors
        assert issue.code is IRIssueCode.NOT_JOINABLE
        assert not issue.suggestions
        assert "no entity reaches all of them" in issue.message


def test_the_limit_is_capped() -> None:
    assert _check({"metrics": ["orders.revenue"], "limit": MAX_ROWS}) == []
    assert _check({"metrics": ["orders.revenue"], "limit": MAX_ROWS + 1}) == [
        ("limit_too_high", "limit")
    ]


def test_shape_errors_come_back_as_issues_with_paths() -> None:
    result = parse_ir(
        {
            "metrics": ["orders.revenue"],
            "filters": [{"member": "orders.order_status", "op": "between", "values": ["a"]}],
        },
        MODEL,
        max_rows=MAX_ROWS,
    )
    assert result.ir is None
    (issue,) = result.issues
    assert (issue.code, issue.path) == (IRIssueCode.BAD_SHAPE, "filters[0]")
    assert "between takes 2 value(s)" in issue.message


# ------------------------------------------------------------------ properties

members = st.sampled_from([*METRICS, *DIMENSIONS, "orders.nope", "nope.revenue", "x.y"])


@st.composite
def irs(draw: st.DrawFn) -> QueryIR:
    """Any shape-valid IR over the model's members, plus some that don't exist."""
    metrics = draw(st.lists(members, max_size=3, unique=True))
    dimensions = draw(st.lists(members.filter(lambda m: m not in metrics), max_size=3, unique=True))
    if not metrics and not dimensions:
        metrics = [draw(st.sampled_from(METRICS))]
    filters = draw(
        st.lists(
            st.fixed_dictionaries(
                {
                    "member": members,
                    "op": st.sampled_from(["equals", "in", "gt", "contains"]),
                    "values": st.lists(
                        st.one_of(
                            st.text(max_size=5),
                            st.integers(),
                            st.booleans(),
                            st.floats(allow_nan=False),
                        ),
                        min_size=1,
                        max_size=1,
                    ),
                }
            ),
            max_size=2,
        )
    )
    limit = draw(st.none() | st.integers(min_value=1, max_value=MAX_ROWS * 2))
    return QueryIR.model_validate(
        {"metrics": metrics, "dimensions": dimensions, "filters": filters, "limit": limit}
    )


def _points_into(ir: QueryIR, path: str) -> bool:
    if path in ("", "limit", "time.dimension"):
        return True
    head, _, rest = path.partition("[")
    index = int(rest.split("]")[0])
    return index < len(getattr(ir, head))


@FAST
@given(irs())
def test_any_ir_validates_without_crashing_and_points_into_itself(ir: QueryIR) -> None:
    for issue in validate_ir(ir, MODEL, max_rows=MAX_ROWS):
        assert _points_into(ir, issue.path), issue
        assert issue.message


@FAST
@given(irs())
def test_unknown_members_are_always_caught_where_they_are(ir: QueryIR) -> None:
    issues = validate_ir(ir, MODEL, max_rows=MAX_ROWS)
    known = set(METRICS) | set(DIMENSIONS)
    for i, ref in enumerate(ir.metrics):
        if ref not in known:
            assert any(
                x.code is IRIssueCode.UNKNOWN_MEMBER and x.path == f"metrics[{i}]" for x in issues
            )
    for i, f in enumerate(ir.filters):
        if f.member not in known:
            assert any(
                x.code is IRIssueCode.UNKNOWN_MEMBER and x.path == f"filters[{i}].member"
                for x in issues
            )


@FAST
@given(irs())
def test_the_limit_rule_holds_exactly(ir: QueryIR) -> None:
    flagged = any(
        i.code is IRIssueCode.LIMIT_TOO_HIGH for i in validate_ir(ir, MODEL, max_rows=MAX_ROWS)
    )
    assert flagged is (ir.limit is not None and ir.limit > MAX_ROWS)


@FAST
@given(st.lists(st.sampled_from(METRICS), min_size=1, max_size=4, unique=True))
def test_known_metrics_alone_always_pass(metrics: list[str]) -> None:
    data: dict[str, Any] = {"metrics": metrics}
    result = parse_ir(data, MODEL, max_rows=MAX_ROWS)
    assert result.ok  # separate totals: no joins, no errors (only certification warnings)


@FAST
@given(
    st.sampled_from(sorted(r for r, t in DIMENSIONS.items() if t is DimensionType.STRING)),
    st.one_of(st.integers(), st.floats(allow_nan=False), st.booleans()),
)
def test_text_members_never_take_non_text_values(member: str, value: object) -> None:
    errors = _check(
        {
            "metrics": ["orders.order_count"],
            "filters": [{"member": member, "op": "equals", "values": [value]}],
        }
    )
    assert ("value_type", "filters[0].values[0]") in errors


json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats(allow_nan=False) | st.text(max_size=8),
    lambda children: (
        st.lists(children, max_size=3) | st.dictionaries(st.text(max_size=8), children, max_size=3)
    ),
    max_leaves=10,
)


@FAST
@given(
    st.dictionaries(
        st.sampled_from(["metrics", "dimensions", "filters", "time", "order_by", "limit", "extra"]),
        json_values,
        max_size=4,
    )
)
def test_any_json_parses_to_an_ir_or_to_issues(data: dict[str, Any]) -> None:
    result = parse_ir(data, MODEL, max_rows=MAX_ROWS)  # never raises
    if result.ir is None:
        assert result.issues
        assert all(i.code is IRIssueCode.BAD_SHAPE for i in result.issues)
