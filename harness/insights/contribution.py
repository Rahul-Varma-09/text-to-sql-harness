"""Contribution analysis (P7.4): when a metric moves between two periods, which segments
moved it. ``ChangeExplainer.explain`` answers ``explain_change``.

**What can be split, and how.** The change is split per segment of each dimension asked
for, so that the segments' contributions add up to the whole change:

- **Additive** metrics (``sum``, ``count``): a segment's contribution is its own change,
  ``current - baseline``. Exact: the segments sum to the total.
- **Ratios**: ``metric`` per ``per`` (both additive: cancellations per order, discounts per
  rupee of order value), or an ``avg`` metric weighted by a count (``weight``, or the
  entity's count metric with the same filters). The overall rate ``R = sum(p_s r_s)``, with
  ``p_s`` a segment's share of the weight and ``r_s`` its rate, moves for two reasons, and
  each segment's contribution is the sum of both:

  - **mix**: ``(p1_s - p0_s) x (r0_s - R0)``, the segment's share of the weight moved (more
    orders from a city that cancels more raises the rate even if no city changed);
  - **rate**: ``p1_s x (r1_s - r0_s)``, the segment's own rate moved.

  Exact too: ``sum(mix + rate) = R1 - R0``. A segment new in the current period counts its
  baseline rate as ``R0`` (it adds no mix of its own); one gone from it adds only mix.

``count_distinct``, ``min`` and ``max`` don't split into parts that add up, so they are
refused rather than explained wrongly.

**Which dimension explains it.** A change spread evenly over a dimension's segments (every
city down 10%) says nothing about where it came from; one concentrated in a few does. Each
dimension scores ``sum(|c_s - e_s|) / (2 x sum(|c_s|))``, where ``e_s`` is the segment's
proportional part of the change (its share of the baseline for additive metrics, of the
current weight for ratios): 0 when every segment moved in proportion, toward 1 when one small
segment moved alone. Dimensions are listed most explanatory first; within one, the
``top`` segments by |contribution|, the rest summed as ``other``.

**Totals come from their own queries**, not from adding segments up: when a result was cut
at the row cap (or an average's column has gaps the weight doesn't see), the segments miss
part of the change, and that part is reported as ``residual`` rather than hidden.

The baseline is the request's, or the period just before the current one (the same number
of whole units for a relative period, the same number of days otherwise), or the same
dates a year earlier. Every query is returned as evidence, so the numbers can be re-run.
"""

import asyncio
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Literal, Self

from pydantic import ConfigDict, Field, model_validator

from harness.core import (
    AbsoluteRange,
    Aggregation,
    CoreModel,
    Dimension,
    DimensionType,
    Filter,
    HarnessError,
    Metric,
    Period,
    QueryIR,
    RelativeRange,
    Scalar,
    SemanticModel,
    TimeWindow,
)
from harness.insights.rules import QueryRunner, RuleRows
from harness.query import resolve_period, validate_ir

ADDITIVE = frozenset({Aggregation.SUM, Aggregation.COUNT})
RESIDUAL_NOTE = 0.005
"""A residual above this share of the change gets a note."""
NOISE = 1e-9
"""A total this small against the change's scale is floating-point noise, shown as 0."""


class ExplainError(HarnessError):
    """The change can't be explained as asked: the metric doesn't split, a member is
    unknown, a dimension is a time."""


# ------------------------------------------------------------------ the split


@dataclass(frozen=True)
class Part:
    """One segment's part of the change."""

    key: Any
    baseline: float | None
    """Its value (additive) or rate (ratio) in the baseline; None when it had none."""
    current: float | None
    change: float
    """Its contribution to the total change."""
    baseline_share: float
    """Its share of the baseline total (additive) or weight (ratio)."""
    current_share: float
    expected: float
    """Its proportional part of the change: what it would contribute if it moved evenly."""
    mix: float = 0.0
    rate: float = 0.0


def _shares(values: Sequence[float]) -> list[float]:
    total = sum(abs(v) for v in values)
    if total == 0:
        return [0.0] * len(values)
    return [abs(v) / total for v in values]


def split_additive(rows: Mapping[Any, tuple[float, float]]) -> list[Part]:
    """``rows``: segment -> (baseline, current). Each segment's change is its contribution."""
    keys = list(rows)
    base = [rows[k][0] for k in keys]
    cur = [rows[k][1] for k in keys]
    p0, p1 = _shares(base), _shares(cur)
    even = p0 if any(p0) else [1 / len(keys)] * len(keys) if keys else []
    total = sum(cur) - sum(base)
    return [
        Part(
            key=k,
            baseline=b,
            current=c,
            change=c - b,
            baseline_share=s0,
            current_share=s1,
            expected=e * total,
        )
        for k, b, c, s0, s1, e in zip(keys, base, cur, p0, p1, even, strict=True)
    ]


@dataclass(frozen=True)
class RatioCell:
    """A segment of a ratio: its weight and rate in each period (rate None: no weight)."""

    w0: float
    r0: float | None
    w1: float
    r1: float | None


def split_ratio(rows: Mapping[Any, RatioCell]) -> list[Part]:
    """Mix and rate per segment; they sum to ``R1 - R0`` over the segments given."""
    keys = list(rows)
    cells = [rows[k] for k in keys]
    w0 = sum(c.w0 for c in cells)
    w1 = sum(c.w1 for c in cells)
    p0 = [c.w0 / w0 if w0 else 0.0 for c in cells]
    p1 = [c.w1 / w1 if w1 else 0.0 for c in cells]
    r_base = sum(p * c.r0 for p, c in zip(p0, cells, strict=True) if c.r0 is not None)
    parts: list[tuple[Any, RatioCell, float, float, float, float]] = []
    for k, c, s0, s1 in zip(keys, cells, p0, p1, strict=True):
        before = c.r0 if c.w0 and c.r0 is not None else r_base
        after = c.r1 if c.w1 and c.r1 is not None else before
        parts.append((k, c, s0, s1, (s1 - s0) * (before - r_base), s1 * (after - before)))
    total = sum(m + r for *_, m, r in parts)
    return [
        Part(
            key=k,
            baseline=c.r0 if c.w0 else None,
            current=c.r1 if c.w1 else None,
            change=m + r,
            baseline_share=s0,
            current_share=s1,
            expected=s1 * total,
            mix=m,
            rate=r,
        )
        for k, c, s0, s1, m, r in parts
    ]


def concentration(parts: Sequence[Part]) -> float:
    """0 when every segment moved in proportion; toward 1 when the change sits in a few."""
    gross = sum(abs(p.change) for p in parts)
    if gross == 0:
        return 0.0
    return min(1.0, sum(abs(p.change - p.expected) for p in parts) / (2 * gross))


# ------------------------------------------------------------------ request and result


class _Strict(CoreModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ChangeRequest(_Strict):
    metric: str
    per: str | None = None
    """Explain ``metric / per`` (both additive) instead of the metric itself."""
    weight: str | None = None
    """For an ``avg`` metric: the count it averages over (default: the entity's count metric
    with the same filters)."""
    time: str
    """The time dimension both periods are on."""
    current: Period
    baseline: Period | None = None
    """Default: per ``versus``."""
    versus: Literal["previous", "year_ago"] = "previous"
    dimensions: tuple[str, ...] = Field(min_length=1, max_length=8)
    filters: tuple[Filter, ...] = ()
    top: int = Field(default=5, ge=1, le=50)
    """Segments listed per dimension; the rest are summed as ``other``."""

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.per is not None and self.weight is not None:
            raise ValueError("give per (a ratio) or weight (an average), not both")
        if len(set(self.dimensions)) != len(self.dimensions):
            raise ValueError("a dimension is listed twice")
        return self


class Contribution(CoreModel):
    segment: Scalar | None
    """The dimension's value; None: the value is not set."""
    label: str
    baseline: float | None
    current: float | None
    change: float
    """This segment's part of the total change."""
    share: float | None
    """``change`` as a share of the total change (None when the total didn't move)."""
    baseline_share: float
    """Of the baseline total (additive) or weight (ratio)."""
    current_share: float
    mix: float | None = None
    rate: float | None = None


class Breakdown(CoreModel):
    dimension: str
    score: float
    """How concentrated the change is in this dimension's segments (0 to 1)."""
    segments: tuple[Contribution, ...]
    other: float
    """The change from the segments not listed."""
    others: int
    residual: float
    """The change no segment accounts for (a result cut at the row cap, gaps in an average)."""
    mix: float | None = None
    rate: float | None = None
    truncated: bool = False


class ChangeExplanation(CoreModel):
    metric: str
    per: str | None
    weight: str | None
    kind: Literal["additive", "ratio"]
    baseline_period: AbsoluteRange
    current_period: AbsoluteRange
    baseline: float | None
    current: float | None
    change: float | None
    change_pct: float | None
    breakdowns: tuple[Breakdown, ...]
    """Most explanatory dimension first."""
    summary: str
    evidence: tuple[QueryIR, ...]
    """Every query the numbers came from."""
    notes: tuple[str, ...] = ()


# ------------------------------------------------------------------ the explainer


@dataclass(frozen=True)
class _Shape:
    kind: Literal["additive", "ratio"]
    members: tuple[str, ...]
    """What each query fetches: (metric,), (numerator, denominator) or (avg, weight)."""
    average: bool


def _words(member: str) -> str:
    return member.split(".", 1)[1].replace("_", " ")


def _fmt(value: float | None) -> str:
    if value is None:
        return "nothing"
    if abs(value) >= 100 or value == int(value):
        return f"{value:,.0f}"
    return f"{value:,.4g}"


def _label(dimension: str, value: Any) -> str:
    return f"{_words(dimension)} not set" if value is None else str(value)


def _segment(value: Any) -> Scalar | None:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    return str(value)


def _float(value: Any) -> float | None:
    return None if value is None else float(value)


def _year_back(day: date) -> date:
    try:
        return day.replace(year=day.year - 1)
    except ValueError:  # 29 February
        return day.replace(year=day.year - 1, day=28)


class ChangeExplainer:
    def __init__(self, *, today: Callable[[], date], max_rows: int) -> None:
        self._today = today
        self._max_rows = max_rows

    def periods(self, request: ChangeRequest) -> tuple[AbsoluteRange, AbsoluteRange]:
        """(baseline, current) as dates."""
        today = self._today()
        start, end = resolve_period(request.current, today)
        current = AbsoluteRange(start=start, end=end)
        if request.baseline is not None:
            b_start, b_end = resolve_period(request.baseline, today)
        elif request.versus == "year_ago":
            b_start, b_end = _year_back(start), _year_back(end)
        elif isinstance(request.current, RelativeRange) and not request.current.include_current:
            doubled = request.current.model_copy(update={"count": 2 * request.current.count})
            b_start, b_end = resolve_period(doubled, today)[0], start - timedelta(days=1)
        else:
            days = (end - start).days + 1
            b_start, b_end = start - timedelta(days=days), start - timedelta(days=1)
        return AbsoluteRange(start=b_start, end=b_end), current

    def shape(self, request: ChangeRequest, model: SemanticModel) -> _Shape:
        metric = model.resolve(request.metric)
        if not isinstance(metric, Metric):
            raise ExplainError(f"{request.metric!r} isn't a metric in the semantic layer")
        for ref in request.dimensions:
            member = model.resolve(ref)
            if not isinstance(member, Dimension):
                raise ExplainError(f"{ref!r} isn't a dimension in the semantic layer")
            if member.type is DimensionType.TIME:
                raise ExplainError(f"{ref!r} is a time; split by it with a granularity instead")
        if request.per is not None:
            per = model.resolve(request.per)
            if not isinstance(per, Metric):
                raise ExplainError(f"{request.per!r} isn't a metric in the semantic layer")
            for ref, m in ((request.metric, metric), (request.per, per)):
                if m.aggregation not in ADDITIVE:
                    raise ExplainError(f"a ratio needs two sums or counts; {ref} isn't one")
            return _Shape("ratio", (request.metric, request.per), average=False)
        if metric.aggregation in ADDITIVE:
            if request.weight is not None:
                raise ExplainError(f"{request.metric} is additive; it takes no weight")
            return _Shape("additive", (request.metric,), average=False)
        if metric.aggregation is Aggregation.AVG:
            weight = request.weight or self._count_for(request.metric, metric, model)
            w = model.resolve(weight)
            if not isinstance(w, Metric) or w.aggregation not in ADDITIVE:
                raise ExplainError(f"the weight {weight!r} must be a sum or count metric")
            return _Shape("ratio", (request.metric, weight), average=True)
        raise ExplainError(
            f"{request.metric} is a {metric.aggregation.value}: its segments don't add up to "
            "the total, so its change can't be split"
        )

    @staticmethod
    def _count_for(ref: str, metric: Metric, model: SemanticModel) -> str:
        entity_name = ref.partition(".")[0]
        entity = model.entity(entity_name)
        counts = [
            m
            for m in (entity.metrics if entity else ())
            if m.aggregation is Aggregation.COUNT and m.filters == metric.filters
        ]
        # counting the averaged column (its non-null rows) is exact; counting rows is close
        counts.sort(key=lambda m: (m.column != metric.column, m.column is not None, m.name))
        if not counts:
            raise ExplainError(
                f"{ref} is an average and its entity has no count with the same filters; "
                "name the weight"
            )
        return f"{entity_name}.{counts[0].name}"

    def _query(
        self, request: ChangeRequest, shape: _Shape, period: AbsoluteRange, dim: str | None
    ) -> QueryIR:
        return QueryIR(
            metrics=shape.members,
            dimensions=(dim,) if dim else (),
            filters=request.filters,
            time=TimeWindow(dimension=request.time, period=period),
        )

    async def explain(
        self, request: ChangeRequest, model: SemanticModel, runner: QueryRunner
    ) -> ChangeExplanation:
        shape = self.shape(request, model)
        baseline_period, current_period = self.periods(request)
        targets: list[str | None] = [None, *request.dimensions]
        queries = [
            self._query(request, shape, period, dim)
            for dim in targets
            for period in (baseline_period, current_period)
        ]
        problems = [
            i.message
            for q in queries[::2]  # the baseline's query per target; the current's is alike
            for i in validate_ir(q, model, max_rows=self._max_rows)
            if i.severity == "error"
        ]
        if problems:
            raise ExplainError("; ".join(dict.fromkeys(problems)))
        results = await asyncio.gather(*(runner.run(q) for q in queries))
        totals = (results[0], results[1])
        b_total, c_total = (self._total(shape, r) for r in totals)
        change = None if b_total is None or c_total is None else c_total - b_total
        notes: list[str] = []
        breakdowns = []
        for i, dim in enumerate(request.dimensions, start=1):
            pair = (results[2 * i], results[2 * i + 1])
            if change is None:
                continue
            breakdowns.append(self._breakdown(request, shape, dim, pair, change))
        breakdowns.sort(key=lambda b: (-b.score, b.dimension))
        for b in breakdowns:
            if b.truncated:
                notes.append(f"the split by {_words(b.dimension)} was cut at the row cap")
            if change and abs(b.residual) > RESIDUAL_NOTE * abs(change):
                notes.append(
                    f"{_fmt(b.residual)} of the change isn't in any {_words(b.dimension)} segment"
                )
        if b_total is None:
            notes.append("the baseline period has no data")
        if c_total is None:
            notes.append("the current period has no data")
        pct = change / abs(b_total) if change is not None and b_total else None
        explanation = ChangeExplanation(
            metric=request.metric,
            per=request.per,
            weight=shape.members[1] if shape.average else None,
            kind=shape.kind,
            baseline_period=baseline_period,
            current_period=current_period,
            baseline=b_total,
            current=c_total,
            change=change,
            change_pct=pct,
            breakdowns=tuple(breakdowns),
            summary="",
            evidence=tuple(queries),
            notes=tuple(notes),
        )
        return explanation.model_copy(update={"summary": summarise(explanation)})

    @staticmethod
    def _rows(rows: RuleRows) -> list[dict[str, Any]]:
        return [dict(zip(rows.keys, values, strict=True)) for values in rows.result.rows]

    def _total(self, shape: _Shape, rows: RuleRows) -> float | None:
        found = self._rows(rows)
        row = found[0] if found else {}
        values = [_float(row.get(m)) for m in shape.members]
        if shape.kind == "additive":
            return values[0] or 0.0
        if shape.average:
            return values[0] if values[1] else None
        numerator, denominator = values
        return (numerator or 0.0) / denominator if denominator else None

    def _breakdown(
        self,
        request: ChangeRequest,
        shape: _Shape,
        dim: str,
        pair: tuple[RuleRows, RuleRows],
        change: float,
    ) -> Breakdown:
        cells: list[dict[Any, list[float | None]]] = [{}, {}]
        for side, rows in enumerate(pair):
            for row in self._rows(rows):
                cells[side][row.get(dim)] = [_float(row.get(m)) for m in shape.members]
        keys = list(dict.fromkeys([*cells[0], *cells[1]]))
        empty: list[float | None] = [None] * len(shape.members)
        if shape.kind == "additive":
            parts = split_additive(
                {
                    k: (
                        cells[0].get(k, empty)[0] or 0.0,
                        cells[1].get(k, empty)[0] or 0.0,
                    )
                    for k in keys
                }
            )
        else:
            parts = split_ratio({k: self._ratio(shape, cells, k, empty) for k in keys})
        ranked = sorted(parts, key=lambda p: (-abs(p.change), _label(dim, p.key)))
        listed, rest = ranked[: request.top], ranked[request.top :]
        accounted = sum(p.change for p in parts)
        ratio = shape.kind == "ratio"
        scale = max(abs(change), sum(abs(p.change) for p in parts))

        def clean(value: float) -> float:
            return 0.0 if abs(value) <= NOISE * scale else value

        return Breakdown(
            dimension=dim,
            score=round(concentration(parts), 6),
            segments=tuple(
                Contribution(
                    segment=_segment(p.key),
                    label=_label(dim, p.key),
                    baseline=p.baseline,
                    current=p.current,
                    change=p.change,
                    share=p.change / change if change else None,
                    baseline_share=p.baseline_share,
                    current_share=p.current_share,
                    mix=clean(p.mix) if ratio else None,
                    rate=clean(p.rate) if ratio else None,
                )
                for p in listed
            ),
            other=clean(sum(p.change for p in rest)),
            others=len(rest),
            residual=clean(change - accounted),
            mix=clean(sum(p.mix for p in parts)) if ratio else None,
            rate=clean(sum(p.rate for p in parts)) if ratio else None,
            truncated=pair[0].result.truncated or pair[1].result.truncated,
        )

    @staticmethod
    def _ratio(
        shape: _Shape, cells: list[dict[Any, list[float | None]]], key: Any, empty: list[Any]
    ) -> RatioCell:
        (a0, b0), (a1, b1) = cells[0].get(key, empty), cells[1].get(key, empty)
        if shape.average:  # (average, weight)
            return RatioCell(w0=b0 or 0.0, r0=a0, w1=b1 or 0.0, r1=a1)
        return RatioCell(
            w0=b0 or 0.0,
            r0=(a0 or 0.0) / b0 if b0 else None,
            w1=b1 or 0.0,
            r1=(a1 or 0.0) / b1 if b1 else None,
        )


def summarise(e: ChangeExplanation) -> str:
    """One paragraph: the move, then the dimension that explains it best and its top
    segments."""
    what = _words(e.metric) + (f" per {_words(e.per)}" if e.per else "")
    when = f"{e.current_period.start} to {e.current_period.end}"
    against = f"{e.baseline_period.start} to {e.baseline_period.end}"
    if e.change is None:
        return f"{what.capitalize()} can't be compared for {when} against {against}: " + (
            "; ".join(e.notes) or "no data"
        )
    if e.change == 0:
        move = "didn't change"
    else:
        verb = "rose" if e.change > 0 else "fell"
        pct = f" ({e.change_pct:+.1%})" if e.change_pct is not None else ""
        move = f"{verb} by {_fmt(abs(e.change))}{pct}"
    text = (
        f"{what.capitalize()} {move}, from {_fmt(e.baseline)} to {_fmt(e.current)} "
        f"({when} against {against})."
    )
    if not e.breakdowns:
        return text
    best = e.breakdowns[0]
    gross = sum(abs(c.change) for c in best.segments) + abs(best.other)
    if gross == 0:
        return text
    # moves much larger than the net change: shares of it (1400%) say little
    offsetting = gross > 2 * abs(e.change)
    drivers = [
        f"{c.label} {'+' if c.change >= 0 else '-'}{_fmt(abs(c.change))}"
        + (f" ({c.share:.0%} of the change)" if c.share is not None and not offsetting else "")
        for c in [c for c in best.segments if c.change][:3]
    ]
    lead = ", where larger moves offset each other" if offsetting else ""
    text += f" By {_words(best.dimension)}{lead}: " + ", ".join(drivers) + "."
    if best.mix is not None and best.rate is not None and e.change:
        if best.mix == 0:
            text += " All of it is segments' own rates moving, not the mix between them."
        elif best.rate == 0:
            text += " All of it is the mix between segments shifting; no segment's rate moved."
        else:
            text += (
                f" Of the change, {_fmt(best.rate)} is segments' own rates moving and "
                f"{_fmt(best.mix)} is the mix between them shifting."
            )
    return text
