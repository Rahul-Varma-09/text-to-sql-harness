"""P3.7 summariser and chart picker on hand-made results: the maths (totals and shares only
where a metric adds up, extremes and means, change over time, a partial last period, empty
groups) and the chart each shape gets. The executor runs only validated plans."""

import asyncio
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest

from harness.core import (
    FakeClock,
    FakeQueryCompiler,
    QueryIR,
    QueryPlan,
    QueryResult,
    ResultColumn,
    Scalar,
)
from harness.query import (
    ChartSpec,
    ChartType,
    Executor,
    NotValidatedError,
    Planner,
    SqlIssue,
    SqlIssueCode,
    SqlValidation,
    pick_chart,
    summarise,
)
from harness.semantic import YamlSemanticStore
from testkit.contracts.compiler import principal

REPO = Path(__file__).resolve().parents[3]
MODEL = asyncio.run(YamlSemanticStore(REPO / "semantic" / "model").load())
TODAY = date(2026, 12, 2)
PLANNER = Planner(
    {"dw_ch": "clickhouse"},
    FakeClock(datetime(2026, 12, 2, 9, tzinfo=UTC)),
    max_rows=100,
    timezone="UTC",
)
LIMITS: dict[str, int] = {"max_bars": 5, "max_series": 3, "label_chars": 12}


def _plan(ir: dict[str, Any]) -> QueryPlan:
    return PLANNER.plan(QueryIR.model_validate(ir), MODEL)


def _result(
    plan: QueryPlan, rows: Sequence[Sequence[Scalar | None]], truncated: bool = False
) -> QueryResult:
    return QueryResult(
        columns=tuple(ResultColumn(name=k, native_type="x") for k in plan.result_keys()),
        rows=tuple(tuple(r) for r in rows),
        truncated=truncated,
        elapsed_ms=1,
    )


BY_CITY = {
    "metrics": ["orders.revenue", "orders.avg_order_value"],
    "dimensions": ["customers.city"],
}
CITY_ROWS: list[tuple[Scalar | None, ...]] = [
    ("Pune", 600.0, 120.0),
    ("Mumbai", 300.0, 150.0),
    (None, 100.0, 50.0),  # orders whose customer is unknown
]


# ------------------------------------------------------------------ summary maths


def test_additive_metrics_get_a_total_and_shares() -> None:
    plan = _plan(BY_CITY)
    revenue, _aov = summarise(plan, _result(plan, CITY_ROWS), top_n=2).metrics
    assert (revenue.metric, revenue.additive, revenue.format) == (
        "orders.revenue",
        True,
        "currency",
    )
    assert (revenue.total, revenue.minimum, revenue.maximum) == (1000.0, 100.0, 600.0)
    assert revenue.mean == pytest.approx(1000 / 3)
    assert [(r.group, r.value, r.share) for r in revenue.highest] == [
        (("Pune",), 600.0, 0.6),
        (("Mumbai",), 300.0, 0.3),
    ]
    assert [(r.group, r.share) for r in revenue.lowest] == [((None,), 0.1), (("Mumbai",), 0.3)]


def test_averages_never_get_a_total_or_shares() -> None:
    plan = _plan(BY_CITY)
    aov = summarise(plan, _result(plan, CITY_ROWS), top_n=2).metrics[1]
    assert (aov.additive, aov.total) == (False, None)  # 120 + 150 + 50 means nothing
    assert all(r.share is None for r in (*aov.highest, *aov.lowest))
    assert (aov.minimum, aov.maximum) == (50.0, 150.0)


def test_empty_groups_and_truncation_are_reported() -> None:
    plan = _plan(BY_CITY)
    summary = summarise(plan, _result(plan, CITY_ROWS, truncated=True), top_n=3)
    assert (summary.rows, summary.truncated, summary.empty_groups) == (3, True, 1)
    assert summary.groups == ("customers.city",)


def test_nulls_and_non_numbers_are_not_counted() -> None:
    plan = _plan({"metrics": ["orders.revenue"], "dimensions": ["customers.city"]})
    rows: list[tuple[Scalar | None, ...]] = [("A", 10), ("B", None), ("C", "12.5"), ("D", True)]
    (revenue,) = summarise(plan, _result(plan, rows), top_n=3).metrics
    assert (revenue.values, revenue.total) == (2, 22.5)


def test_a_single_total_names_no_groups() -> None:
    plan = _plan({"metrics": ["orders.revenue"]})
    (revenue,) = summarise(plan, _result(plan, [(4200.5,)]), top_n=3).metrics
    assert (revenue.total, revenue.highest, revenue.change) == (4200.5, (), None)


MONTHLY: dict[str, Any] = {
    "metrics": ["orders.order_count"],
    "time": {
        "dimension": "orders.order_date",
        "period": {"kind": "relative", "unit": "month", "count": 3},
        "granularity": "month",
    },
}


def test_change_from_the_first_to_the_last_period() -> None:
    plan = _plan(MONTHLY)  # Sep-Nov: all finished
    rows: list[tuple[Scalar | None, ...]] = [
        ("2026-10-01T00:00:00", 50),
        ("2026-09-01T00:00:00", 40),
        ("2026-11-01T00:00:00", 30),
    ]
    change = summarise(plan, _result(plan, rows), top_n=3).metrics[0].change
    assert change is not None
    assert (change.first_period, change.last_period) == (
        "2026-09-01T00:00:00",
        "2026-11-01T00:00:00",
    )
    assert (change.first, change.last, change.absolute) == (40, 30, -10)
    assert change.relative == pytest.approx(-0.25)
    assert change.last_partial is False


def test_the_current_period_is_marked_partial_and_zero_has_no_ratio() -> None:
    plan = _plan(
        {
            **MONTHLY,
            "time": {
                **MONTHLY["time"],
                "period": {
                    "kind": "relative",
                    "unit": "month",
                    "count": 2,
                    "include_current": True,
                },
            },
        }
    )
    rows: list[tuple[Scalar | None, ...]] = [("2026-11-01", 0), ("2026-12-01", 7)]
    change = summarise(plan, _result(plan, rows), top_n=3).metrics[0].change
    assert change is not None
    assert (change.absolute, change.relative, change.last_partial) == (7, None, True)


def test_change_sums_series_only_when_the_metric_adds_up() -> None:
    per_city = {
        **MONTHLY,
        "metrics": ["orders.order_count", "orders.avg_order_value"],
        "dimensions": ["customers.city"],
    }
    plan = _plan(per_city)
    rows: list[tuple[Scalar | None, ...]] = [
        ("Pune", "2026-09-01", 10, 100.0),
        ("Mumbai", "2026-09-01", 20, 200.0),
        ("Pune", "2026-11-01", 15, 90.0),
        ("Mumbai", "2026-11-01", 30, 210.0),
    ]
    count, aov = summarise(plan, _result(plan, rows), top_n=3).metrics
    assert count.change is not None
    assert (count.change.first, count.change.last) == (30, 45)  # both cities summed
    assert aov.change is None  # two averages per month: no single series to compare


# ------------------------------------------------------------------ chart choice


def _chart(ir: dict[str, Any], rows: Sequence[Sequence[Scalar | None]]) -> ChartSpec:
    plan = _plan(ir)
    result = _result(plan, rows)
    return pick_chart(plan, result, summarise(plan, result, top_n=3), **LIMITS)


def test_a_single_number_is_a_kpi() -> None:
    chart = _chart({"metrics": ["orders.revenue", "orders.discounts"]}, [(10.0, 2.0)])
    assert (chart.type, chart.y) == (ChartType.KPI, ("orders.revenue", "orders.discounts"))


def test_a_trend_is_a_line() -> None:
    chart = _chart(MONTHLY, [("2026-09-01", 1), ("2026-10-01", 2)])
    assert (chart.type, chart.x, chart.series) == (ChartType.LINE, "orders.order_date.month", None)


def test_a_trend_per_city_is_a_line_per_city_while_few() -> None:
    ir = {**MONTHLY, "dimensions": ["customers.city"]}
    few = [(c, m, 1) for c in ("A", "B", "C") for m in ("2026-09-01", "2026-10-01")]
    chart = _chart(ir, few)
    assert (chart.type, chart.series) == (ChartType.LINE, "customers.city")
    many = [(c, m, 1) for c in ("A", "B", "C", "D") for m in ("2026-09-01", "2026-10-01")]
    assert _chart(ir, many).type is ChartType.TABLE


def test_categories_are_bars_until_there_are_too_many() -> None:
    ir = {"metrics": ["orders.revenue"], "dimensions": ["customers.city"]}
    chart = _chart(ir, [("Pune", 1.0), ("Mumbai", 2.0)])
    assert (chart.type, chart.x, chart.horizontal) == (ChartType.BAR, "customers.city", False)
    long_labels = _chart(ir, [("Navi Mumbai West", 1.0), ("Pune", 2.0)])
    assert long_labels.horizontal is True
    six = [(f"City {i}", float(i)) for i in range(6)]
    assert _chart(ir, six).type is ChartType.TABLE  # more than max_bars


def test_two_dimensions_stack_only_when_the_metric_adds_up() -> None:
    rows = [(c, s, 1.0) for c in ("Pune", "Mumbai") for s in ("A", "B")]
    count = _chart(
        {"metrics": ["orders.order_count"], "dimensions": ["customers.city", "customers.segment"]},
        rows,
    )
    assert (count.type, count.x, count.series, count.stacked) == (
        ChartType.BAR,
        "customers.city",
        "customers.segment",
        True,
    )
    avg = _chart(
        {
            "metrics": ["orders.avg_order_value"],
            "dimensions": ["customers.city", "customers.segment"],
        },
        rows,
    )
    assert (avg.type, avg.stacked) == (ChartType.BAR, False)  # averages side by side


def test_money_next_to_counts_is_a_table() -> None:
    chart = _chart(
        {"metrics": ["orders.revenue", "orders.order_count"], "dimensions": ["customers.city"]},
        [("Pune", 10.0, 1)],
    )
    assert chart.type is ChartType.TABLE


def test_no_rows_is_a_table() -> None:
    assert (
        _chart({"metrics": ["orders.revenue"], "dimensions": ["customers.city"]}, []).type
        is ChartType.TABLE
    )


# ------------------------------------------------------------------ executor


async def test_the_executor_runs_only_validated_plans() -> None:
    compiler = FakeQueryCompiler([{"customers.city": "Pune", "orders.revenue": 5.0}])
    executor = Executor(compiler, top_n=3, max_bars=5, max_series=3, label_chars=12)
    plan = _plan({"metrics": ["orders.revenue"], "dimensions": ["customers.city"]})
    refused = SqlValidation(issues=(SqlIssue(code=SqlIssueCode.TOO_COSTLY, message="x"),))
    with pytest.raises(NotValidatedError):
        await executor.run(plan, refused, principal("harness_ro"))
    assert compiler.executed == []
    done = await executor.run(plan, SqlValidation(rows_scanned=10), principal("harness_ro"))
    assert done.result.rows == (("Pune", 5.0),)
    assert done.summary.metrics[0].total == 5.0
    assert done.chart.type is ChartType.BAR
    assert compiler.executed == [plan]
