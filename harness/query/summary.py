"""Summariser (P3.7): the facts an answer states about a result, computed here so the
composer (P3.8) only phrases them and every number it writes can be checked against these.

Per metric: how many rows have a value; the lowest, highest and mean; for additive metrics
(sums and counts) the total and each named group's share of it (an average or a distinct
count does not add up across groups, so it gets neither); the highest and lowest groups; and
over time, the change from the first to the last period, with the last one marked partial
when it is the current, unfinished period. Groups are the dimension values of a row, kept as
values (``None`` is a group with no value, e.g. shipments without a trip)."""

from collections import defaultdict
from collections.abc import Sequence
from typing import Literal

from harness.core import CoreModel, QueryPlan, QueryResult, Scalar

Group = tuple[Scalar | None, ...]


class Ranked(CoreModel):
    group: Group
    """The row's dimension values (and time bucket), in result order."""
    value: float
    share: float | None = None
    """Of the metric's total, for additive metrics."""


class Change(CoreModel):
    """First period to last, over the whole result (summed per period when additive)."""

    first_period: Scalar
    last_period: Scalar
    first: float
    last: float
    absolute: float
    relative: float | None
    """``absolute / first``; None when ``first`` is zero."""
    last_partial: bool
    """The last period is the current one, so far."""


class MetricSummary(CoreModel):
    metric: str
    format: Literal["number", "currency", "percent"]
    additive: bool
    values: int
    """Rows with a value."""
    total: float | None = None
    minimum: float | None = None
    maximum: float | None = None
    mean: float | None = None
    highest: tuple[Ranked, ...] = ()
    lowest: tuple[Ranked, ...] = ()
    change: Change | None = None


class Summary(CoreModel):
    rows: int
    truncated: bool
    """More rows existed than the answer shows; totals cover only those shown."""
    groups: tuple[str, ...]
    """The result columns that name a row's group: dimensions, then the time bucket."""
    empty_groups: int
    """Rows whose group has no value in some dimension."""
    metrics: tuple[MetricSummary, ...]


def _number(value: Scalar | None) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    try:
        return float(value)
    except ValueError:
        return None


def _change(
    plan: QueryPlan,
    periods: Sequence[Scalar | None],
    values: Sequence[float | None],
    additive: bool,
) -> Change | None:
    """Only when a single series can be read off: one period per row, or an additive metric
    summed per period."""
    per_period: dict[Scalar, float] = {}
    counted: dict[Scalar, int] = defaultdict(int)
    for period, value in zip(periods, values, strict=True):
        if period is None or value is None:
            continue
        counted[period] += 1
        per_period[period] = per_period.get(period, 0.0) + value
    if len(per_period) < 2 or (not additive and any(n > 1 for n in counted.values())):
        return None
    ordered = sorted(per_period, key=str)  # ISO dates and datetimes sort as text
    first_period, last_period = ordered[0], ordered[-1]
    first, last = per_period[first_period], per_period[last_period]
    window = plan.window
    partial = window is not None and window.end >= plan.today
    return Change(
        first_period=first_period,
        last_period=last_period,
        first=first,
        last=last,
        absolute=last - first,
        relative=(last - first) / first if first else None,
        last_partial=partial,
    )


def summarise(plan: QueryPlan, result: QueryResult, *, top_n: int) -> Summary:
    names = [c.name for c in result.columns]
    group_names = [n for n in names if n in set(plan.ir.dimensions) | {plan.time_key}]
    group_at = [names.index(n) for n in group_names]
    groups: list[Group] = [tuple(row[i] for i in group_at) for row in result.rows]
    time_at = names.index(plan.time_key) if plan.time_key in names else None
    metrics: list[MetricSummary] = []
    for metric in plan.ir.metrics:
        if metric not in names:
            continue
        member = plan.members[metric]
        at = names.index(metric)
        values = [_number(row[at]) for row in result.rows]
        present = [(g, v) for g, v in zip(groups, values, strict=True) if v is not None]
        nums = [v for _, v in present]
        # a metric repeated across groups (orders by a shipment's FC) doesn't add up
        additive = member.additive and metric.split(".", 1)[0] not in plan.repeated
        total = sum(nums) if additive and nums else None
        summary = MetricSummary(
            metric=metric, format=member.format, additive=additive, values=len(nums)
        )
        if nums:
            ranked = sorted(present, key=lambda gv: gv[1], reverse=True)

            def rank(
                pairs: list[tuple[Group, float]], total: float | None = total
            ) -> tuple[Ranked, ...]:
                return tuple(
                    Ranked(group=g, value=v, share=(v / total if total else None)) for g, v in pairs
                )

            many = len(present) > 1 and bool(group_names)
            summary = summary.model_copy(
                update={
                    "total": total,
                    "minimum": min(nums),
                    "maximum": max(nums),
                    "mean": sum(nums) / len(nums),
                    "highest": rank(ranked[:top_n]) if many else (),
                    "lowest": rank(ranked[::-1][:top_n]) if many else (),
                    "change": (
                        _change(
                            plan,
                            [row[time_at] for row in result.rows],
                            values,
                            member.additive,
                        )
                        if time_at is not None
                        else None
                    ),
                }
            )
        metrics.append(summary)
    return Summary(
        rows=len(result.rows),
        truncated=result.truncated,
        groups=tuple(group_names),
        empty_groups=sum(1 for g in groups if any(v is None for v in g)),
        metrics=tuple(metrics),
    )
