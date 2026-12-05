"""Anomaly detection (P7.3): each monitored metric, per segment, as a time series; the latest
periods tested against what the series' own history says to expect.

**The test**, per series (``detect``), for each tested period *t* against the periods
before it:

1. **Trend**: a Theil-Sen line through the history (the median of all pairwise slopes, the
   median intercept). Robust to outliers, and it follows steady growth or decline, so a
   series that simply grows isn't an anomaly.
2. **Season** (``season`` periods per cycle, e.g. 7 for daily data with a weekly pattern):
   the median of the detrended history at each position of the cycle. 1: no season.
3. **Residuals**: history minus trend minus season. Their spread is the MAD (median absolute
   deviation) scaled by 1.4826 to estimate a standard deviation; it is floored at 1% of the
   series' typical size, so a perfectly flat history doesn't make every wobble infinite.
4. **Robust z** of period *t*: (observed - expected - median residual) / spread, where
   expected = trend + season at *t*. An anomaly when |z| >= ``threshold`` (3.5 by default,
   the usual cut for modified z-scores) in a direction the monitor alerts on.

Medians and the MAD, not means and standard deviations: one past spike doesn't inflate the
spread and hide the next one.

**Monitors** (INSIGHTS_MONITORS_FILE) say what to watch: the metric, its time dimension and
grain, how many complete periods of history to read, the segments (dimensions) to split by,
the season, which direction is good, and the threshold. A sum or count with no rows in a
period is 0 for that period (nothing happened); an average with none is missing.

**A finding** per anomalous period: kind ``anomaly``; a move in the good direction is
``growth``, otherwise a ``mistake``; confidence rises with |z| (0.5 at the threshold, toward
0.99); the impact, when the monitor asks for it on a money metric, is |observed - expected|;
the evidence is the metric for that segment over exactly that period, so re-running it
reproduces the observed value; the key is the monitor and the period, so each anomalous
period is a finding of its own.
"""

import calendar
import hashlib
import json
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import ConfigDict, Field, NonNegativeInt, ValidationError, model_validator

from harness.core import (
    AbsoluteRange,
    Aggregation,
    Clock,
    CoreModel,
    Evidence,
    Filter,
    FilterOp,
    Finding,
    FindingCategory,
    FindingKind,
    Granularity,
    HarnessError,
    Impact,
    Measure,
    MeasureKind,
    QueryIR,
    RelativeRange,
    SemanticModel,
    TimeWindow,
)
from harness.insights.rules import QueryRunner, Recorder
from harness.query import period_start, resolve_period, validate_ir

DETECTOR = "anomaly"
MAD_TO_SD = 1.4826
"""MAD x this estimates the standard deviation of normally distributed noise."""
FLOOR = 0.01
"""The spread is at least this share of the series' typical size."""


class AnomalyError(HarnessError):
    """The monitors file can't be loaded or a monitor doesn't fit."""


# ------------------------------------------------------------------ the test


@dataclass(frozen=True)
class Point:
    index: int
    observed: float
    expected: float
    z: float
    history: int
    """How many earlier periods it was judged against."""


def theil_sen(xs: Sequence[float], ys: Sequence[float]) -> tuple[float, float]:
    """(slope, intercept) of the Theil-Sen line through the points."""
    slopes = [
        (ys[j] - ys[i]) / (xs[j] - xs[i])
        for i in range(len(xs))
        for j in range(i + 1, len(xs))
        if xs[j] != xs[i]
    ]
    slope = statistics.median(slopes) if slopes else 0.0
    intercept = statistics.median(y - slope * x for x, y in zip(xs, ys, strict=True))
    return slope, intercept


def score(values: Sequence[float | None], t: int, season: int) -> Point | None:
    """The robust z of ``values[t]`` against ``values[:t]``; None when either is missing."""
    observed = values[t]
    history = [(i, v) for i, v in enumerate(values[:t]) if v is not None]
    if observed is None or len(history) < 2:
        return None
    xs = [float(i) for i, _ in history]
    ys = [v for _, v in history]
    slope, intercept = theil_sen(xs, ys)
    detrended = [(int(x), y - (intercept + slope * x)) for x, y in zip(xs, ys, strict=True)]
    seasonal = [0.0] * season
    if season > 1:
        for k in range(season):
            at_k = [d for i, d in detrended if i % season == k]
            seasonal[k] = statistics.median(at_k) if at_k else 0.0
    residuals = [d - seasonal[i % season] for i, d in detrended]
    centre = statistics.median(residuals)
    mad = statistics.median(abs(r - centre) for r in residuals)
    typical = statistics.median(abs(y) for y in ys)
    spread = max(MAD_TO_SD * mad, FLOOR * typical, 1e-9)
    expected = intercept + slope * t + seasonal[t % season]
    z = (observed - expected - centre) / spread
    return Point(index=t, observed=observed, expected=expected, z=z, history=len(history))


Direction = Literal["up", "down", "both"]


def detect(
    values: Sequence[float | None],
    *,
    season: int,
    threshold: float,
    test_periods: int,
    min_history: int,
    direction: Direction = "both",
) -> list[Point]:
    """The anomalous points among the last ``test_periods`` of ``values``."""
    found: list[Point] = []
    for t in range(max(0, len(values) - test_periods), len(values)):
        known = sum(v is not None for v in values[:t])
        if known < max(min_history, 2 * season):
            continue
        point = score(values, t, season)
        if point is None or abs(point.z) < threshold:
            continue
        if (direction == "up" and point.z < 0) or (direction == "down" and point.z > 0):
            continue
        found.append(point)
    return found


def confidence(z: float, threshold: float) -> float:
    """0.5 at the threshold, rising toward 0.99 as |z| grows."""
    return min(0.99, max(0.5, 1 - threshold / (2 * abs(z))))


# ------------------------------------------------------------------ periods


def next_period(start: date, unit: Granularity) -> date:
    match unit:
        case Granularity.DAY:
            return start + timedelta(days=1)
        case Granularity.WEEK:
            return start + timedelta(days=7)
        case Granularity.MONTH | Granularity.QUARTER | Granularity.YEAR:
            months = {Granularity.MONTH: 1, Granularity.QUARTER: 3, Granularity.YEAR: 12}[unit]
            month = start.month - 1 + months
            return date(start.year + month // 12, month % 12 + 1, 1)


def periods(start: date, end: date, unit: Granularity) -> list[date]:
    """The start of every ``unit`` from ``start``'s to ``end``'s, in order."""
    found, at = [], period_start(start, unit)
    while at <= end:
        found.append(at)
        at = next_period(at, unit)
    return found


def period_end(start: date, unit: Granularity) -> date:
    return next_period(start, unit) - timedelta(days=1)


def period_label(start: date, unit: Granularity) -> str:
    match unit:
        case Granularity.DAY:
            return start.isoformat()
        case Granularity.WEEK:
            return f"the week of {start.isoformat()}"
        case Granularity.MONTH:
            return f"{calendar.month_name[start.month]} {start.year}"
        case Granularity.QUARTER:
            return f"Q{(start.month - 1) // 3 + 1} {start.year}"
        case Granularity.YEAR:
            return str(start.year)


# ------------------------------------------------------------------ monitors


class _Strict(CoreModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MonitorImpact(_Strict):
    factor: float = Field(default=1.0, gt=0)
    basis: str = Field(min_length=1)


class Monitor(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    title: str = Field(min_length=1)
    """What the metric is, as a noun: "Weekly revenue"."""
    domain: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    metric: str
    time: str
    """The metric's time dimension."""
    granularity: Granularity
    lookback: int = Field(ge=3, le=730)
    """Complete periods of history read (the current, partial one is never tested)."""
    dimensions: tuple[str, ...] = ()
    """Segments: one series per combination of values."""
    filters: tuple[Filter, ...] = ()
    season: int = Field(default=1, ge=1, le=366)
    good: Literal["up", "down", "none"] = "none"
    """Which way is good: a move that way is growth, the other way a mistake."""
    alert: Direction = "both"
    threshold: float = Field(default=3.5, gt=0)
    test_periods: int = Field(default=1, ge=1, le=12)
    min_history: int = Field(default=8, ge=3)
    impact: MonitorImpact | None = None
    """For a money metric: the impact is |observed - expected| x factor."""
    summary: str = Field(
        default="{segment}: {observed} in {period}, against {expected} expected ({change}).",
        min_length=1,
    )

    @model_validator(mode="after")
    def _enough(self) -> Self:
        if self.lookback < max(self.min_history, 2 * self.season) + self.test_periods:
            raise ValueError("lookback is too short for min_history, two seasons and the tests")
        return self

    def query(self) -> QueryIR:
        return QueryIR(
            metrics=(self.metric,),
            dimensions=self.dimensions,
            filters=self.filters,
            time=TimeWindow(
                dimension=self.time,
                period=RelativeRange(unit=self.granularity, count=self.lookback),
                granularity=self.granularity,
            ),
        )


class MonitorsFile(_Strict):
    version: int = Field(ge=1)
    monitors: tuple[Monitor, ...] = ()


def load_monitors(path: Path) -> tuple[str, tuple[Monitor, ...]]:
    """(version, monitors) from ``path``: ``v<version>@<content hash>``. A missing or bad
    file, or an id used twice, is an ``AnomalyError``."""
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise AnomalyError(f"the monitors file {path} can't be read: {exc.strerror}") from exc
    try:
        parsed = MonitorsFile.model_validate(yaml.safe_load(content) or {})
    except yaml.YAMLError as exc:
        raise AnomalyError(f"{path} isn't valid YAML: {exc}") from exc
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        raise AnomalyError(f"{path} is malformed: {details}") from exc
    ids = [m.id for m in parsed.monitors]
    if dupes := sorted({i for i in ids if ids.count(i) > 1}):
        raise AnomalyError(f"monitor ids used more than once: {', '.join(dupes)}")
    version = f"v{parsed.version}@{hashlib.sha256(content).hexdigest()[:12]}"
    return version, parsed.monitors


def fit(monitor: Monitor, model: SemanticModel, *, max_rows: int) -> list[str]:
    """What stops ``monitor`` running against ``model`` (empty: it fits)."""
    problems = [
        i.message
        for i in validate_ir(monitor.query(), model, max_rows=max_rows)
        if i.severity == "error"
    ]
    metric = model.resolve(monitor.metric)
    if monitor.impact is not None and getattr(metric, "format", None) != "currency":
        problems.append(f"{monitor.metric} isn't a money metric, so it can't carry an impact")
    return problems


# ------------------------------------------------------------------ the detector


@dataclass
class Series:
    segment: dict[str, Any]
    unset: tuple[str, ...]
    values: list[float | None] = field(default_factory=list)


def _bucket(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


class MonitorOutcome(CoreModel):
    monitor_id: str
    status: Literal["ok", "anomalous", "skipped", "failed"]
    series: NonNegativeInt = 0
    anomalies: NonNegativeInt = 0
    message: str = ""


def _fmt(value: float) -> str:
    return f"{value:,.2f}".rstrip("0").rstrip(".") if value % 1 else f"{value:,.0f}"


def _words(member: str) -> str:
    return member.split(".", 1)[1].replace("_", " ")


class AnomalyDetector:
    def __init__(
        self,
        monitors: Sequence[Monitor],
        version: str,
        runner: QueryRunner,
        findings: Recorder,
        clock: Clock,
        *,
        today: Callable[[], date],
        currency: str,
        max_rows: int,
    ) -> None:
        self.monitors = tuple(monitors)
        self.version = version
        self._runner = runner
        self._findings = findings
        self._clock = clock
        self._today = today
        self._currency = currency
        self._max_rows = max_rows

    async def run(self, model: SemanticModel) -> list[MonitorOutcome]:
        outcomes = []
        for monitor in self.monitors:
            problems = fit(monitor, model, max_rows=self._max_rows)
            if problems:
                outcomes.append(
                    MonitorOutcome(
                        monitor_id=monitor.id, status="skipped", message="; ".join(problems)
                    )
                )
                continue
            outcomes.append(await self._run_one(monitor, model))
        return outcomes

    async def _run_one(self, monitor: Monitor, model: SemanticModel) -> MonitorOutcome:
        try:
            rows = await self._runner.run(monitor.query())
        except HarnessError as exc:
            return MonitorOutcome(monitor_id=monitor.id, status="failed", message=str(exc))
        start, end = resolve_period(
            RelativeRange(unit=monitor.granularity, count=monitor.lookback), self._today()
        )
        buckets = periods(start, end, monitor.granularity)
        metric = model.resolve(monitor.metric)
        additive = getattr(metric, "aggregation", None) in {Aggregation.SUM, Aggregation.COUNT}
        all_series = self._series(monitor, rows.keys, rows.result.rows, buckets, additive)
        found = 0
        for series in all_series:
            for point in detect(
                series.values,
                season=monitor.season,
                threshold=monitor.threshold,
                test_periods=monitor.test_periods,
                min_history=monitor.min_history,
                direction=monitor.alert,
            ):
                await self._findings.record(
                    self._finding(monitor, series, buckets[point.index], point)
                )
                found += 1
        cut = "the result was cut at the row cap; " if rows.result.truncated else ""
        return MonitorOutcome(
            monitor_id=monitor.id,
            status="anomalous" if found else "ok",
            series=len(all_series),
            anomalies=found,
            message=cut.rstrip("; "),
        )

    def _series(
        self,
        monitor: Monitor,
        keys: Sequence[str],
        rows: Sequence[Sequence[Any]],
        buckets: list[date],
        additive: bool,
    ) -> list[Series]:
        time_key = f"{monitor.time}.{monitor.granularity.value}"
        at = {b: i for i, b in enumerate(buckets)}
        by_segment: dict[tuple[Any, ...], Series] = {}
        for values in rows:
            row = dict(zip(keys, values, strict=True))
            index = at.get(_bucket(row.get(time_key)))  # type: ignore[arg-type]
            if index is None:
                continue
            ident = tuple(row.get(d) for d in monitor.dimensions)
            series = by_segment.get(ident)
            if series is None:
                series = Series(
                    segment={d: row[d] for d in monitor.dimensions if row.get(d) is not None},
                    unset=tuple(d for d in monitor.dimensions if row.get(d) is None),
                    values=[0.0 if additive else None] * len(buckets),
                )
                by_segment[ident] = series
            value = row.get(monitor.metric)
            series.values[index] = None if value is None else float(value)
        if not by_segment and not monitor.dimensions and additive:
            by_segment[()] = Series(segment={}, unset=(), values=[0.0] * len(buckets))
        return list(by_segment.values())

    def _finding(self, monitor: Monitor, series: Series, bucket: date, point: Point) -> Finding:
        now = self._clock.now()
        rose = point.z > 0
        good = monitor.good == ("up" if rose else "down")
        where = ", ".join(
            [f"{_words(k)} {v}" for k, v in series.segment.items()]
            + [f"{_words(k)} not set" for k in series.unset]
        )
        label = period_label(bucket, monitor.granularity)
        change = (
            f"{(point.observed - point.expected) / abs(point.expected):+.0%}"
            if point.expected
            else "from nothing"
        )
        summary = monitor.summary.format(
            segment=where or "overall",
            period=label,
            observed=_fmt(point.observed),
            expected=_fmt(point.expected),
            change=change,
        )
        narrowed = tuple(
            Filter(member=member, op=FilterOp.EQUALS, values=(value,))
            for member, value in series.segment.items()
        ) + tuple(Filter(member=member, op=FilterOp.IS_NOT_SET) for member in series.unset)
        evidence_ir = QueryIR(
            metrics=(monitor.metric,),
            filters=(*monitor.filters, *narrowed),
            time=TimeWindow(
                dimension=monitor.time,
                period=AbsoluteRange(start=bucket, end=period_end(bucket, monitor.granularity)),
            ),
        )
        series_json = json.dumps(series.values[: point.index + 1], separators=(",", ":"))
        impact = (
            Impact(
                amount=Decimal(
                    str(round(abs(point.observed - point.expected) * monitor.impact.factor, 2))
                ),
                currency=self._currency,
                basis=monitor.impact.basis,
            )
            if monitor.impact is not None
            else None
        )
        return Finding(
            kind=FindingKind.ANOMALY,
            category=FindingCategory.GROWTH if good else FindingCategory.MISTAKE,
            domain=monitor.domain,
            title=f"{monitor.title} {'jumped' if rose else 'fell'} in {label}"
            + (f" ({where})" if where else ""),
            summary=summary,
            metrics=(monitor.metric,),
            segment=series.segment,
            evidence=(
                Evidence(
                    ir=evidence_ir,
                    measure=Measure(kind=MeasureKind.VALUE, metric=monitor.metric),
                    observed=point.observed,
                    expected=point.expected,
                    sample_size=point.history,
                    as_of=now,
                    result_hash="sha256:" + hashlib.sha256(series_json.encode()).hexdigest(),
                ),
            ),
            impact=impact,
            confidence=confidence(point.z, monitor.threshold),
            detector=DETECTOR,
            detector_version=f"{monitor.id}@{self.version}",
            detected_at=now,
            key=f"{monitor.id}|{bucket.isoformat()}" + "".join(f"|{m}:unset" for m in series.unset),
        )
