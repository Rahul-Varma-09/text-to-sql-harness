"""Chart-spec picker (P3.7): how a result is best shown, from its shape alone. The spec names
result columns; the web app draws it with Chart.js (P4) from the rows it already has.

- one row and no groups: ``kpi`` (the numbers themselves)
- a time bucket, alone or with one dimension of at most ``QUERY_CHART_MAX_SERIES`` values and
  one metric: ``line`` (series by that dimension)
- one dimension of at most ``QUERY_CHART_MAX_BARS`` values: ``bar``, horizontal when a label
  is longer than ``QUERY_CHART_LABEL_CHARS``
- two dimensions and one metric, the second with at most ``QUERY_CHART_MAX_SERIES`` values:
  ``bar`` by the first, a series per value of the second, stacked when the metric adds up
- everything else, and metrics of different kinds (money next to counts): ``table``"""

from enum import StrEnum

from harness.core import CoreModel, QueryPlan, QueryResult
from harness.query.summary import Summary


class ChartType(StrEnum):
    KPI = "kpi"
    LINE = "line"
    BAR = "bar"
    TABLE = "table"


class ChartSpec(CoreModel):
    type: ChartType
    x: str | None = None
    """The category or time axis (a result column)."""
    y: tuple[str, ...] = ()
    """The metrics drawn."""
    series: str | None = None
    """A dimension whose values become separate lines or bar series."""
    stacked: bool = False
    horizontal: bool = False
    reason: str
    """Why this type, for the trace and the reviewer."""


def _distinct(result: QueryResult, column: str) -> int:
    at = [c.name for c in result.columns].index(column)
    return len({row[at] for row in result.rows})


def _longest_label(result: QueryResult, column: str) -> int:
    at = [c.name for c in result.columns].index(column)
    return max((len(str(row[at])) for row in result.rows), default=0)


def pick_chart(
    plan: QueryPlan,
    result: QueryResult,
    summary: Summary,
    *,
    max_bars: int,
    max_series: int,
    label_chars: int,
) -> ChartSpec:
    metrics = tuple(m.metric for m in summary.metrics)
    dims = list(plan.ir.dimensions)
    time = plan.time_key
    if not result.rows or not metrics:
        return ChartSpec(type=ChartType.TABLE, y=metrics, reason="nothing to draw")
    if len({plan.members[m].format for m in metrics}) > 1:
        return ChartSpec(
            type=ChartType.TABLE, y=metrics, reason="metrics of different kinds share no axis"
        )
    if not dims and len(result.rows) == 1:
        return ChartSpec(type=ChartType.KPI, y=metrics, reason="a single value per metric")
    if time is not None and len(result.rows) > 1:
        if not dims:
            return ChartSpec(type=ChartType.LINE, x=time, y=metrics, reason="a trend over time")
        if len(dims) == 1 and len(metrics) == 1 and _distinct(result, dims[0]) <= max_series:
            return ChartSpec(
                type=ChartType.LINE,
                x=time,
                y=metrics,
                series=dims[0],
                reason=f"a trend per {dims[0]}",
            )
        return ChartSpec(
            type=ChartType.TABLE, y=metrics, reason=f"too many series for one chart (>{max_series})"
        )
    if len(dims) == 1:
        if len(result.rows) > max_bars:
            return ChartSpec(
                type=ChartType.TABLE, y=metrics, reason=f"more than {max_bars} categories"
            )
        return ChartSpec(
            type=ChartType.BAR,
            x=dims[0],
            y=metrics,
            horizontal=_longest_label(result, dims[0]) > label_chars,
            reason=f"a comparison across {dims[0]}",
        )
    if len(dims) == 2 and len(metrics) == 1:
        across, by = dims
        if _distinct(result, across) <= max_bars and _distinct(result, by) <= max_series:
            return ChartSpec(
                type=ChartType.BAR,
                x=across,
                y=metrics,
                series=by,
                stacked=summary.metrics[0].additive,
                horizontal=_longest_label(result, across) > label_chars,
                reason=f"{across} broken down by {by}",
            )
    return ChartSpec(type=ChartType.TABLE, y=metrics, reason="too many groupings to draw")
