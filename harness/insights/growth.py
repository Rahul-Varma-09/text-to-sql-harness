"""Growth detectors (P7.5): where the business could grow, as findings of kind
``growth_opportunity``. Four kinds, each declared in INSIGHTS_GROWTH_FILE and run through the
semantic layer like the rules and monitors:

- **peer** (benchmarking): segments (cities, centres) compared on a rate (``metric`` per
  ``per``) over a window. A segment clearly behind its peers (robust z past ``threshold``
  on the bad side, against the peers' median and MAD) is an opportunity sized by closing the
  gap to the peers' ``benchmark`` quantile (the top quartile by default): ``(benchmark -
  rate) x its volume``, in money when the metric is.
- **affinity** (baskets): items (or categories) that appear in the same basket (an order)
  more often than chance. For items A and B over N baskets: confidence ``P(B|A)``, lift
  ``P(B|A) / P(B)``, and a two-proportion z of ``P(B|A)`` against ``P(B|not A)``. A pair
  with enough baskets together, lift, confidence and z is a cross-sell to try: the baskets
  with A but no B are the ones to reach.
- **cohort** (shifts): members grouped by when they joined (customers by registration
  month); a cohort's activity per member at each age (orders per customer in its first,
  second... month) compared with earlier cohorts at the same age. The newest cohort to reach
  an age, clearly ahead of or behind the earlier ones (robust z), is a finding: ahead, find
  what changed and keep it; behind, a re-engagement opportunity sized by the gap.
- **channel** (shifts): each channel's share of a metric per period over a window; a share
  trending steadily (Kendall's tau of share against time at least ``min_tau``) by at least
  ``min_shift`` (on a Theil-Sen line, so one odd period doesn't make or break it) is where
  demand is moving.

Robust statistics throughout (medians, MAD, Theil-Sen, ranks): a single odd segment, cohort
or period doesn't set the bar for the others. Every finding carries the query that
reproduces its numbers; the key makes the same opportunity found again update one finding.
"""

import hashlib
import itertools
import json
import math
import statistics
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import ConfigDict, Field, NonNegativeInt, ValidationError

from harness.core import (
    AbsoluteRange,
    Aggregation,
    Clock,
    CoreModel,
    Dimension,
    DimensionType,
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
    Metric,
    QueryIR,
    RelativeRange,
    SemanticModel,
    TimeWindow,
)
from harness.insights.anomaly import (
    MAD_TO_SD,
    _bucket,
    confidence,
    period_end,
    period_label,
    periods,
    theil_sen,
)
from harness.insights.rules import QueryRunner, Recorder, RuleRows
from harness.query import period_start, resolve_period, validate_ir

DETECTOR = "growth"
FLOOR = 0.01
"""A spread is at least this share of the typical value."""
ADDITIVE = frozenset({Aggregation.SUM, Aggregation.COUNT})


class GrowthError(HarnessError):
    """The growth file can't be loaded."""


# ------------------------------------------------------------------ robust helpers


def _spread(values: Sequence[float], centre: float) -> float:
    mad = statistics.median(abs(v - centre) for v in values)
    return max(MAD_TO_SD * mad, FLOOR * abs(centre), 1e-9)


def quantile(values: Sequence[float], q: float) -> float:
    """The ``q`` quantile of ``values``, interpolated linearly between ranks."""
    ordered = sorted(values)
    at = q * (len(ordered) - 1)
    low = math.floor(at)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (at - low)


def kendall_tau(values: Sequence[float]) -> float:
    """Kendall's tau of ``values`` against their order: 1 always rising, -1 always falling."""
    n = len(values)
    if n < 2:
        return 0.0
    s = sum(
        (values[j] > values[i]) - (values[j] < values[i]) for i in range(n) for j in range(i + 1, n)
    )
    return s / (n * (n - 1) / 2)


# ------------------------------------------------------------------ peer benchmarking


@dataclass(frozen=True)
class PeerScore:
    key: Any
    rate: float
    volume: float
    z: float
    """Against the peers' median, in robust spreads (negative: below)."""
    median: float
    benchmark: float
    gap: float
    """What closing the gap to the benchmark is worth, in the metric's units."""


def lagging_peers(
    rows: Mapping[Any, tuple[float, float]],
    *,
    good: Literal["up", "down"],
    benchmark: float,
    threshold: float,
    min_volume: float,
    min_peers: int,
) -> list[PeerScore]:
    """``rows``: peer -> (metric, volume). The peers clearly behind, largest gap first."""
    eligible = {k: (n / v, v) for k, (n, v) in rows.items() if v >= min_volume and v > 0}
    if len(eligible) < min_peers:
        return []
    rates = [r for r, _ in eligible.values()]
    median = statistics.median(rates)
    spread = _spread(rates, median)
    bench = quantile(rates, benchmark if good == "up" else 1 - benchmark)
    found = []
    for key, (rate, volume) in eligible.items():
        z = (rate - median) / spread
        behind = z <= -threshold if good == "up" else z >= threshold
        gap = (bench - rate if good == "up" else rate - bench) * volume
        if behind and gap > 0:
            found.append(PeerScore(key, rate, volume, z, median, bench, gap))
    return sorted(found, key=lambda p: (-p.gap, str(p.key)))


# ------------------------------------------------------------------ basket affinity


@dataclass(frozen=True)
class Pair:
    antecedent: Any
    consequent: Any
    together: int
    with_antecedent: int
    with_consequent: int
    baskets: int
    confidence: float
    """P(consequent | antecedent)."""
    otherwise: float
    """P(consequent | not antecedent)."""
    lift: float
    z: float

    @property
    def missing(self) -> int:
        """Baskets with the antecedent but not the consequent: the ones to reach."""
        return self.with_antecedent - self.together

    @property
    def expected(self) -> float:
        """Baskets with both if the two were independent."""
        return self.with_antecedent * self.with_consequent / self.baskets


def _direction(a: Any, b: Any, n_ab: int, n_a: int, n_b: int, n: int) -> Pair:
    conf = n_ab / n_a
    rest = n - n_a
    otherwise = (n_b - n_ab) / rest if rest else 0.0
    p = n_b / n
    se = math.sqrt(p * (1 - p) * (1 / n_a + 1 / rest)) if rest and 0 < p < 1 else 0.0
    z = (conf - otherwise) / se if se else 0.0
    return Pair(a, b, n_ab, n_a, n_b, n, conf, otherwise, conf / p if p else 0.0, z)


def affinities(
    baskets: Mapping[Any, frozenset[Any]],
    *,
    min_support: int,
    min_lift: float,
    min_confidence: float,
    threshold: float,
) -> list[Pair]:
    """Pairs bought together more than chance, strongest first; one direction per pair (the
    one with the stronger z)."""
    n = len(baskets)
    if n == 0:
        return []
    single: dict[Any, int] = {}
    both: dict[tuple[Any, Any], int] = {}
    for items in baskets.values():
        for item in items:
            single[item] = single.get(item, 0) + 1
        for a, b in itertools.combinations(sorted(items, key=str), 2):
            both[(a, b)] = both.get((a, b), 0) + 1
    found = []
    for (a, b), n_ab in both.items():
        if n_ab < min_support:
            continue
        forward = _direction(a, b, n_ab, single[a], single[b], n)
        backward = _direction(b, a, n_ab, single[b], single[a], n)
        best = max(forward, backward, key=lambda p: (p.z, p.confidence, str(p.antecedent)))
        if best.lift >= min_lift and best.confidence >= min_confidence and best.z >= threshold:
            found.append(best)
    return sorted(found, key=lambda p: (-p.z, str(p.antecedent), str(p.consequent)))


# ------------------------------------------------------------------ cohort shifts


@dataclass(frozen=True)
class CohortScore:
    cohort: int
    """Index into the cohorts, oldest first."""
    age: int
    value: float
    expected: float
    """The earlier cohorts' median at the same age."""
    z: float
    history: int


def cohort_shifts(
    matrix: Sequence[Sequence[float | None]], *, threshold: float, min_history: int
) -> list[CohortScore]:
    """``matrix[c][a]``: cohort ``c``'s value at age ``a`` (None: not reached or too
    small). At each age, the newest cohort to reach it against the earlier ones."""
    found = []
    ages = max((len(row) for row in matrix), default=0)
    for age in range(ages):
        reached = [
            (c, v) for c, row in enumerate(matrix) if age < len(row) and (v := row[age]) is not None
        ]
        if len(reached) < min_history + 1:
            continue
        *earlier, (cohort, value) = reached
        history = [v for _, v in earlier]
        centre = statistics.median(history)
        z = (value - centre) / _spread(history, centre)
        if abs(z) >= threshold:
            found.append(CohortScore(cohort, age, value, centre, z, len(history)))
    return found


# ------------------------------------------------------------------ channel shifts


@dataclass(frozen=True)
class ShareShift:
    key: Any
    start: float
    """The share at the window's start, on the Theil-Sen line."""
    end: float
    tau: float
    shares: tuple[float, ...]

    @property
    def shift(self) -> float:
        return self.end - self.start


def share_shifts(
    series: Mapping[Any, Sequence[float]],
    *,
    min_shift: float,
    min_tau: float,
) -> list[ShareShift]:
    """``series``: channel -> its value per period (all the same length). Channels whose
    share moved steadily by at least ``min_shift``, largest move first."""
    keys = list(series)
    if not keys:
        return []
    length = len(series[keys[0]])
    totals = [sum(series[k][i] for k in keys) for i in range(length)]
    live = [i for i, t in enumerate(totals) if t > 0]
    if len(live) < 3:
        return []
    found = []
    for key in keys:
        shares = [series[key][i] / totals[i] for i in live]
        slope, intercept = theil_sen([float(i) for i in live], shares)
        start, end = intercept + slope * live[0], intercept + slope * live[-1]
        tau = kendall_tau(shares)
        shift = end - start
        if abs(shift) >= min_shift and abs(tau) >= min_tau and (shift > 0) == (tau > 0):
            found.append(ShareShift(key, start, end, tau, tuple(shares)))
    return sorted(found, key=lambda s: (-abs(s.shift), str(s.key)))


def trend_confidence(tau: float, min_tau: float) -> float:
    """0.5 at ``min_tau``, rising linearly to 0.99 at a perfectly steady trend."""
    if min_tau >= 1:
        return 0.99
    return min(0.99, max(0.5, 0.5 + 0.49 * (abs(tau) - min_tau) / (1 - min_tau)))


# ------------------------------------------------------------------ the file


class _Strict(CoreModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GrowthImpact(_Strict):
    basis: str = Field(min_length=1)
    factor: float = Field(default=1.0, gt=0)


class _Base(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    title: str = Field(min_length=1)
    """What is measured, as a noun: "Billed value per shipment"."""
    domain: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    filters: tuple[Filter, ...] = ()


class PeerDetector(_Base):
    type: Literal["peer"]
    metric: str
    per: str
    """The volume the rate is per (a sum or count); also each peer's weight."""
    peers: str
    """The dimension whose values are compared."""
    time: str
    window: RelativeRange
    good: Literal["up", "down"]
    benchmark: float = Field(default=0.75, gt=0.5, lt=1)
    """The peers' quantile (on the good side) a lagging peer is sized against."""
    threshold: float = Field(default=2.0, gt=0)
    min_volume: float = Field(default=1, gt=0)
    min_peers: int = Field(default=5, ge=3)
    impact: GrowthImpact | None = None

    def query(self) -> QueryIR:
        return QueryIR(
            metrics=(self.metric, self.per),
            dimensions=(self.peers,),
            filters=self.filters,
            time=TimeWindow(dimension=self.time, period=self.window),
        )


class AffinityDetector(_Base):
    type: Literal["affinity"]
    basket: str
    """The dimension that groups lines into baskets (an order id)."""
    item: str
    """What is in the basket (an item, a category)."""
    count: str
    """A count metric of the lines (used to group them)."""
    time: str
    window: RelativeRange
    min_support: int = Field(default=5, ge=1)
    min_lift: float = Field(default=1.5, gt=1)
    min_confidence: float = Field(default=0.1, gt=0, le=1)
    threshold: float = Field(default=3.0, gt=0)
    max_findings: int = Field(default=10, ge=1, le=100)

    def query(self) -> QueryIR:
        return QueryIR(
            metrics=(self.count,),
            dimensions=(self.basket, self.item),
            filters=self.filters,
            time=TimeWindow(dimension=self.time, period=self.window),
        )


class CohortDetector(_Base):
    type: Literal["cohort"]
    cohort: str
    """The time dimension members joined on (customers.registered_at)."""
    size: str
    """A count of members, on the cohort's entity."""
    metric: str
    """The activity (a sum or count), joined to the members."""
    time: str
    """When the activity happened."""
    grain: Granularity = Granularity.MONTH
    cohorts: int = Field(default=12, ge=6, le=60)
    ages: int = Field(default=3, ge=1, le=24)
    good: Literal["up", "down"] = "up"
    threshold: float = Field(default=3.0, gt=0)
    min_size: int = Field(default=10, ge=1)
    min_history: int = Field(default=4, ge=3)
    impact: GrowthImpact | None = None

    @property
    def window(self) -> RelativeRange:
        return RelativeRange(unit=self.grain, count=self.cohorts)

    def queries(self) -> tuple[QueryIR, QueryIR]:
        """(members per cohort, activity per raw join date and period)."""
        sizes = QueryIR(
            metrics=(self.size,),
            time=TimeWindow(dimension=self.cohort, period=self.window, granularity=self.grain),
        )
        activity = QueryIR(
            metrics=(self.metric,),
            dimensions=(self.cohort,),
            filters=self.filters,
            time=TimeWindow(dimension=self.time, period=self.window, granularity=self.grain),
        )
        return sizes, activity


class ChannelDetector(_Base):
    type: Literal["channel"]
    metric: str
    """A sum or count whose split across channels is watched."""
    channel: str
    time: str
    grain: Granularity = Granularity.WEEK
    periods: int = Field(default=12, ge=6, le=104)
    min_shift: float = Field(default=0.05, gt=0, lt=1)
    """Share points (0.05 = 5 points) the channel must have moved over the window."""
    min_tau: float = Field(default=0.5, gt=0, le=1)

    @property
    def window(self) -> RelativeRange:
        return RelativeRange(unit=self.grain, count=self.periods)

    def query(self) -> QueryIR:
        return QueryIR(
            metrics=(self.metric,),
            dimensions=(self.channel,),
            filters=self.filters,
            time=TimeWindow(dimension=self.time, period=self.window, granularity=self.grain),
        )


GrowthSpec = Annotated[
    PeerDetector | AffinityDetector | CohortDetector | ChannelDetector,
    Field(discriminator="type"),
]


class GrowthFile(_Strict):
    version: int = Field(ge=1)
    detectors: tuple[GrowthSpec, ...] = ()


def load_growth(path: Path) -> tuple[str, tuple[GrowthSpec, ...]]:
    """(version, detectors) from ``path``: ``v<version>@<content hash>``."""
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise GrowthError(f"the growth file {path} can't be read: {exc.strerror}") from exc
    try:
        parsed = GrowthFile.model_validate(yaml.safe_load(content) or {})
    except yaml.YAMLError as exc:
        raise GrowthError(f"{path} isn't valid YAML: {exc}") from exc
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        raise GrowthError(f"{path} is malformed: {details}") from exc
    ids = [d.id for d in parsed.detectors]
    if dupes := sorted({i for i in ids if ids.count(i) > 1}):
        raise GrowthError(f"detector ids used more than once: {', '.join(dupes)}")
    version = f"v{parsed.version}@{hashlib.sha256(content).hexdigest()[:12]}"
    return version, parsed.detectors


def _queries(spec: GrowthSpec) -> tuple[QueryIR, ...]:
    if isinstance(spec, CohortDetector):
        return spec.queries()
    return (spec.query(),)


def fit(spec: GrowthSpec, model: SemanticModel, *, max_rows: int) -> list[str]:
    """What stops ``spec`` running against ``model`` (empty: it fits)."""
    try:
        queries = _queries(spec)
    except ValidationError as exc:
        return [str(e["msg"]).removeprefix("Value error, ") for e in exc.errors()]
    problems = [
        i.message
        for q in queries
        for i in validate_ir(q, model, max_rows=max_rows)
        if i.severity == "error"
    ]
    if problems:
        return list(dict.fromkeys(problems))

    def metric(ref: str) -> Metric:
        found = model.resolve(ref)
        if not isinstance(found, Metric):  # validate_ir checked it
            raise GrowthError(f"{ref} isn't a metric")
        return found

    def additive(*refs: str) -> None:
        problems.extend(
            f"{ref} must be a sum or count"
            for ref in refs
            if metric(ref).aggregation not in ADDITIVE
        )

    def money(ref: str, impact: GrowthImpact | None) -> None:
        if impact is not None and metric(ref).format != "currency":
            problems.append(f"{ref} isn't a money metric, so it can't carry an impact")

    match spec:
        case PeerDetector():
            additive(spec.metric, spec.per)
            money(spec.metric, spec.impact)
        case AffinityDetector():
            if metric(spec.count).aggregation is not Aggregation.COUNT:
                problems.append(f"{spec.count} must be a count")
        case CohortDetector():
            additive(spec.metric)
            if metric(spec.size).aggregation not in {Aggregation.COUNT, Aggregation.COUNT_DISTINCT}:
                problems.append(f"{spec.size} must count members")
            money(spec.metric, spec.impact)
        case ChannelDetector():
            additive(spec.metric)
    for ref in _dimensions(spec):
        dim = model.resolve(ref)
        if isinstance(dim, Dimension) and dim.type is DimensionType.TIME:
            problems.append(f"{ref} is a time; it can't group {spec.type} values")
    return problems


def _dimensions(spec: GrowthSpec) -> tuple[str, ...]:
    match spec:
        case PeerDetector():
            return (spec.peers,)
        case AffinityDetector():
            return (spec.basket, spec.item)
        case ChannelDetector():
            return (spec.channel,)
        case _:
            return ()


# ------------------------------------------------------------------ the detector


class GrowthOutcome(CoreModel):
    detector_id: str
    type: str
    status: Literal["ok", "found", "skipped", "failed"]
    findings: NonNegativeInt = 0
    message: str = ""


def _words(member: str) -> str:
    return member.split(".", 1)[1].replace("_", " ")


def _fmt(value: float) -> str:
    if abs(value) >= 100 or value == int(value):
        return f"{value:,.0f}"
    return f"{value:,.3g}"


def _rows(rows: RuleRows) -> list[dict[str, Any]]:
    return [dict(zip(rows.keys, values, strict=True)) for values in rows.result.rows]


def _hash(payload: Any) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()


def _label(dimension: str, value: Any) -> str:
    return f"{_words(dimension)} not set" if value is None else str(value)


def _narrow(dimension: str, value: Any) -> Filter:
    if value is None:
        return Filter(member=dimension, op=FilterOp.IS_NOT_SET)
    return Filter(member=dimension, op=FilterOp.EQUALS, values=(value,))


class GrowthDetector:
    def __init__(
        self,
        detectors: Sequence[GrowthSpec],
        version: str,
        runner: QueryRunner,
        findings: Recorder,
        clock: Clock,
        *,
        today: Callable[[], date],
        currency: str,
        max_rows: int,
    ) -> None:
        self.detectors = tuple(detectors)
        self.version = version
        self._runner = runner
        self._findings = findings
        self._clock = clock
        self._today = today
        self._currency = currency
        self._max_rows = max_rows

    async def run(self, model: SemanticModel) -> list[GrowthOutcome]:
        outcomes = []
        for spec in self.detectors:
            problems = fit(spec, model, max_rows=self._max_rows)
            if problems:
                outcomes.append(
                    GrowthOutcome(
                        detector_id=spec.id,
                        type=spec.type,
                        status="skipped",
                        message="; ".join(problems),
                    )
                )
                continue
            try:
                found, cut = await self._run_one(spec)
            except HarnessError as exc:
                outcomes.append(
                    GrowthOutcome(
                        detector_id=spec.id, type=spec.type, status="failed", message=str(exc)
                    )
                )
                continue
            for finding in found:
                await self._findings.record(finding)
            outcomes.append(
                GrowthOutcome(
                    detector_id=spec.id,
                    type=spec.type,
                    status="found" if found else "ok",
                    findings=len(found),
                    message="the result was cut at the row cap" if cut else "",
                )
            )
        return outcomes

    async def _run_one(self, spec: GrowthSpec) -> tuple[list[Finding], bool]:
        match spec:
            case PeerDetector():
                return await self._peer(spec)
            case AffinityDetector():
                return await self._affinity(spec)
            case CohortDetector():
                return await self._cohort(spec)
            case ChannelDetector():
                return await self._channel(spec)

    def _range(self, window: RelativeRange) -> AbsoluteRange:
        start, end = resolve_period(window, self._today())
        return AbsoluteRange(start=start, end=end)

    def _finding(
        self,
        spec: GrowthSpec,
        *,
        title: str,
        summary: str,
        metrics: tuple[str, ...],
        segment: dict[str, Any],
        evidence: Evidence,
        certainty: float,
        key: str,
        impact: Impact | None = None,
    ) -> Finding:
        return Finding(
            kind=FindingKind.GROWTH_OPPORTUNITY,
            category=FindingCategory.GROWTH,
            domain=spec.domain,
            title=title,
            summary=summary,
            metrics=metrics,
            segment={k: v for k, v in segment.items() if v is not None},
            evidence=(evidence,),
            impact=impact,
            confidence=certainty,
            detector=DETECTOR,
            detector_version=f"{spec.type}:{spec.id}@{self.version}",
            detected_at=self._clock.now(),
            key=key,
        )

    def _impact(self, impact: GrowthImpact | None, amount: float) -> Impact | None:
        if impact is None:
            return None
        return Impact(
            amount=Decimal(str(round(amount * impact.factor, 2))),
            currency=self._currency,
            basis=impact.basis,
        )

    # -------------------------------------------------------------- peer

    async def _peer(self, spec: PeerDetector) -> tuple[list[Finding], bool]:
        rows = await self._runner.run(spec.query())
        table = {
            r.get(spec.peers): (float(r.get(spec.metric) or 0), float(r.get(spec.per) or 0))
            for r in _rows(rows)
        }
        window = self._range(spec.window)
        found = []
        for p in lagging_peers(
            table,
            good=spec.good,
            benchmark=spec.benchmark,
            threshold=spec.threshold,
            min_volume=spec.min_volume,
            min_peers=spec.min_peers,
        ):
            label = _label(spec.peers, p.key)
            rate_words = spec.title[0].lower() + spec.title[1:]
            found.append(
                self._finding(
                    spec,
                    title=f"{label} lags its peers on {rate_words}",
                    summary=(
                        f"{label}'s {rate_words} was {_fmt(p.rate)} ({_words(spec.per)} "
                        f"{_fmt(p.volume)}), against {_fmt(p.benchmark)} for the top "
                        f"{1 - spec.benchmark:.0%} of {_words(spec.peers)} peers (median "
                        f"{_fmt(p.median)}). Matching them is "
                        f"worth {_fmt(p.gap)} {_words(spec.metric)} over "
                        f"{window.start} to {window.end}."
                    ),
                    metrics=(spec.metric, spec.per),
                    segment={spec.peers: p.key},
                    evidence=Evidence(
                        ir=QueryIR(
                            metrics=(spec.metric, spec.per),
                            filters=(*spec.filters, _narrow(spec.peers, p.key)),
                            time=TimeWindow(dimension=spec.time, period=window),
                        ),
                        measure=Measure(kind=MeasureKind.RATIO, metric=spec.metric, per=spec.per),
                        observed=p.rate,
                        expected=p.benchmark,
                        sample_size=round(p.volume),
                        as_of=self._clock.now(),
                        result_hash=_hash([str(p.key), table[p.key]]),
                    ),
                    certainty=confidence(p.z, spec.threshold),
                    key=f"{spec.id}|{p.key if p.key is not None else '<unset>'}",
                    impact=self._impact(spec.impact, p.gap),
                )
            )
        return found, rows.result.truncated

    # -------------------------------------------------------------- affinity

    async def _affinity(self, spec: AffinityDetector) -> tuple[list[Finding], bool]:
        rows = await self._runner.run(spec.query())
        baskets: dict[Any, set[Any]] = {}
        for r in _rows(rows):
            basket, item = r.get(spec.basket), r.get(spec.item)
            if basket is None or item is None:
                continue
            baskets.setdefault(basket, set()).add(item)
        window = self._range(spec.window)
        pairs = affinities(
            {k: frozenset(v) for k, v in baskets.items()},
            min_support=spec.min_support,
            min_lift=spec.min_lift,
            min_confidence=spec.min_confidence,
            threshold=spec.threshold,
        )[: spec.max_findings]
        found = []
        for p in pairs:
            a, b = str(p.antecedent), str(p.consequent)
            found.append(
                self._finding(
                    spec,
                    title=f"Baskets with {a} take {b} {p.lift:.1f}x as often as others",
                    summary=(
                        f"{p.confidence:.0%} of the {p.with_antecedent} baskets with {a} also "
                        f"had {b}, against {p.otherwise:.0%} of the other baskets (lift "
                        f"{p.lift:.1f}, {p.baskets} baskets from {window.start} to "
                        f"{window.end}). {p.missing} baskets with {a} had no {b}: offer it there."
                    ),
                    metrics=(spec.count,),
                    segment={},
                    evidence=Evidence(
                        ir=QueryIR(
                            metrics=(spec.count,),
                            dimensions=(spec.basket, spec.item),
                            filters=(
                                *spec.filters,
                                Filter(
                                    member=spec.item,
                                    op=FilterOp.IN,
                                    values=(p.antecedent, p.consequent),
                                ),
                            ),
                            time=TimeWindow(dimension=spec.time, period=window),
                        ),
                        measure=Measure(
                            kind=MeasureKind.PAIRS,
                            metric=spec.count,
                            dimension=spec.item,
                            basket=spec.basket,
                            items=(p.antecedent, p.consequent),
                        ),
                        observed=p.together,
                        expected=p.expected,
                        sample_size=p.baskets,
                        as_of=self._clock.now(),
                        result_hash=_hash(
                            [a, b, p.together, p.with_antecedent, p.with_consequent, p.baskets]
                        ),
                    ),
                    certainty=confidence(p.z, spec.threshold),
                    key=f"{spec.id}|{'|'.join(sorted([a, b]))}",
                )
            )
        return found, rows.result.truncated

    # -------------------------------------------------------------- cohort

    async def _cohort(self, spec: CohortDetector) -> tuple[list[Finding], bool]:
        size_query, activity_query = spec.queries()
        sizes_rows = await self._runner.run(size_query)
        activity_rows = await self._runner.run(activity_query)
        window = self._range(spec.window)
        starts = periods(window.start, window.end, spec.grain)
        at = {s: i for i, s in enumerate(starts)}
        size = [0.0] * len(starts)
        size_key = f"{spec.cohort}.{spec.grain.value}"
        for r in _rows(sizes_rows):
            i = at.get(_bucket(r.get(size_key)))  # type: ignore[arg-type]
            if i is not None:
                size[i] += float(r.get(spec.size) or 0)
        activity = [[0.0] * len(starts) for _ in starts]
        time_key = f"{spec.time}.{spec.grain.value}"
        for r in _rows(activity_rows):
            joined = _bucket(r.get(spec.cohort))
            when = _bucket(r.get(time_key))
            if joined is None or when is None:
                continue
            c, t = at.get(period_start(joined, spec.grain)), at.get(when)
            if c is not None and t is not None and t >= c:
                activity[c][t] += float(r.get(spec.metric) or 0)
        matrix: list[list[float | None]] = []
        for c in range(len(starts)):
            reached = min(spec.ages, len(starts) - c)
            matrix.append(
                [
                    activity[c][c + a] / size[c] if size[c] >= spec.min_size else None
                    for a in range(reached)
                ]
            )
        found = []
        unit = spec.grain.value
        for s in cohort_shifts(matrix, threshold=spec.threshold, min_history=spec.min_history):
            ahead = (s.z > 0) == (spec.good == "up")
            cohort = starts[s.cohort]
            label = period_label(cohort, spec.grain)
            measure = spec.title[0].lower() + spec.title[1:]
            gap = abs(s.expected - s.value) * size[s.cohort]
            age_end = period_end(starts[s.cohort + s.age], spec.grain)
            found.append(
                self._finding(
                    spec,
                    title=(
                        f"Customers who joined in {label} are "
                        f"{'ahead of' if ahead else 'behind'} earlier cohorts on {measure}"
                    ),
                    summary=(
                        f"In {unit} {s.age + 1} after joining, the {label} cohort "
                        f"({_fmt(size[s.cohort])} members) reached {_fmt(s.value)} {measure}, "
                        f"against {_fmt(s.expected)} for the {s.history} cohorts before it at "
                        "the same age. "
                        + (
                            "Find out what changed for them and keep it."
                            if ahead
                            else f"Bringing them to that level is worth {_fmt(gap)} "
                            f"{_words(spec.metric)}."
                        )
                    ),
                    metrics=(spec.metric, spec.size),
                    segment={},
                    evidence=Evidence(
                        ir=QueryIR(
                            metrics=(spec.metric,),
                            filters=(
                                *spec.filters,
                                Filter(
                                    member=spec.cohort,
                                    op=FilterOp.BETWEEN,
                                    values=(
                                        cohort.isoformat(),
                                        period_end(cohort, spec.grain).isoformat(),
                                    ),
                                ),
                            ),
                            time=TimeWindow(
                                dimension=spec.time,
                                period=AbsoluteRange(start=starts[s.cohort + s.age], end=age_end),
                            ),
                        ),
                        measure=Measure(kind=MeasureKind.PER_SAMPLE, metric=spec.metric),
                        observed=s.value,
                        expected=s.expected,
                        sample_size=round(size[s.cohort]),
                        as_of=self._clock.now(),
                        result_hash=_hash([str(cohort), s.age, matrix[s.cohort]]),
                    ),
                    certainty=confidence(s.z, spec.threshold),
                    key=f"{spec.id}|{cohort.isoformat()}|age{s.age}",
                    impact=None if ahead else self._impact(spec.impact, gap),
                )
            )
        return found, sizes_rows.result.truncated or activity_rows.result.truncated

    # -------------------------------------------------------------- channel

    async def _channel(self, spec: ChannelDetector) -> tuple[list[Finding], bool]:
        rows = await self._runner.run(spec.query())
        window = self._range(spec.window)
        starts = periods(window.start, window.end, spec.grain)
        at = {s: i for i, s in enumerate(starts)}
        time_key = f"{spec.time}.{spec.grain.value}"
        series: dict[Any, list[float]] = {}
        for r in _rows(rows):
            i = at.get(_bucket(r.get(time_key)))  # type: ignore[arg-type]
            if i is None:
                continue
            values = series.setdefault(r.get(spec.channel), [0.0] * len(starts))
            values[i] += float(r.get(spec.metric) or 0)
        found = []
        measure = spec.title[0].lower() + spec.title[1:]
        span = f"{len(starts)} {spec.grain.value}s"
        for s in share_shifts(series, min_shift=spec.min_shift, min_tau=spec.min_tau):
            label = _label(spec.channel, s.key)
            rose = s.shift > 0
            found.append(
                self._finding(
                    spec,
                    title=(
                        f"{label}'s share of {measure} {'rose' if rose else 'fell'} from "
                        f"{s.start:.0%} to {s.end:.0%} over {span}"
                    ),
                    summary=(
                        f"{label} {'gained' if rose else 'lost'} {abs(s.shift):.1%} points of "
                        f"{measure} from {window.start} to {window.end}, steadily (Kendall tau "
                        f"{s.tau:+.2f}): "
                        + (
                            "demand is moving to it; make sure it can take more."
                            if rose
                            else "demand is moving away from it; find out where it went and why."
                        )
                    ),
                    metrics=(spec.metric,),
                    segment={spec.channel: s.key},
                    evidence=Evidence(
                        ir=QueryIR(
                            metrics=(spec.metric,),
                            dimensions=(spec.channel,),
                            filters=spec.filters,
                            time=TimeWindow(
                                dimension=spec.time, period=window, granularity=spec.grain
                            ),
                        ),
                        measure=Measure(
                            kind=MeasureKind.SHARE_TREND,
                            metric=spec.metric,
                            dimension=spec.channel,
                            items=(s.key,),
                        ),
                        observed=s.end,
                        expected=s.start,
                        sample_size=len(starts),
                        as_of=self._clock.now(),
                        result_hash=_hash([str(s.key), s.shares]),
                    ),
                    certainty=trend_confidence(s.tau, spec.min_tau),
                    key=f"{spec.id}|{s.key if s.key is not None else '<unset>'}",
                )
            )
        return found, rows.result.truncated
