"""Answer composition cases (P3.8): plans over the starter model with hand-made results, as
the composer receives them. Shared by the composer's unit tests, the fact-sheet snapshot and
the replay test."""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from harness.core import (
    FakeClock,
    QueryIR,
    QueryPlan,
    QueryResult,
    ResultColumn,
    Scalar,
    SemanticModel,
)
from harness.query import Execution, Planner, pick_chart, summarise

REPO = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 2, 9, tzinfo=UTC)
PLANNER = Planner({"dw_ch": "clickhouse"}, FakeClock(NOW), max_rows=100, timezone="Asia/Kolkata")

BY_CITY_QUESTION = "What was revenue by city over the last 3 months for UPI and card orders?"
BY_CITY: dict[str, Any] = {
    "metrics": ["orders.revenue", "orders.avg_order_value"],
    "dimensions": ["customers.city"],
    "filters": [
        {"member": "orders.is_cancelled", "op": "equals", "values": [False]},
        {"member": "orders.payment_method", "op": "in", "values": ["UPI", "Card"]},
    ],
    "time": {
        "dimension": "orders.order_date",
        "period": {"kind": "relative", "unit": "month", "count": 3},
    },
    "order_by": [{"member": "orders.revenue", "direction": "desc"}],
}
BY_CITY_ROWS: list[tuple[Scalar | None, ...]] = [
    ("Pune", 1234567.89, 1520.5),
    ("Mumbai", 845000.0, 1730.25),
    ("Nagpur", 120500.5, 980.0),
    (None, 15000.0, 750.0),
]

MONTHLY_QUESTION = "How many orders did we get each month this quarter?"
MONTHLY: dict[str, Any] = {
    "metrics": ["orders.order_count"],
    "time": {
        "dimension": "orders.order_date",
        "period": {"kind": "relative", "unit": "quarter", "count": 1, "include_current": True},
        "granularity": "month",
    },
}
MONTHLY_ROWS: list[tuple[Scalar | None, ...]] = [
    ("2026-10-01T00:00:00.000", 412),
    ("2026-11-01T00:00:00.000", 468),
    ("2026-12-01T00:00:00.000", 37),
]


def execution(
    ir: dict[str, Any],
    rows: Sequence[Sequence[Scalar | None]],
    model: SemanticModel,
    *,
    truncated: bool = False,
) -> tuple[QueryPlan, Execution]:
    plan = PLANNER.plan(QueryIR.model_validate(ir), model)
    result = QueryResult(
        columns=tuple(ResultColumn(name=k, native_type="x") for k in plan.result_keys()),
        rows=tuple(tuple(r) for r in rows),
        truncated=truncated,
        elapsed_ms=3,
    )
    summary = summarise(plan, result, top_n=3)
    chart = pick_chart(plan, result, summary, max_bars=25, max_series=6, label_chars=12)
    return plan, Execution(result=result, summary=summary, chart=chart)
