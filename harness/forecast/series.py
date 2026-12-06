"""Series builder (P8.1): each forecast series a certified metric as a time series, at every
level of its hierarchy, ready for the models (P8.2), backtests (P8.3) and reconciliation (P8.4).

**What is forecast** comes from FORECAST_SERIES_FILE: the metric, its time dimension and
grain, how many complete periods of history to read (the current, partial period is never
read), the season, filters, and a **hierarchy**: dimensions from coarse to fine
(``[customers.state, customers.city]``). The total is level 0; level *k* splits by the first
*k* dimensions, so a node's key is its whole path (state and city), a child always has
exactly one parent, and a city name used in two states is two nodes.

**Only certified metrics.** A forecast is published to people who act on it, so the metric
must be certified by its Domain Head (P2.7); an uncertified one is skipped with the reason.
A hierarchy needs a sum or count: children of anything else don't add up to their parent, so
they couldn't be reconciled. A spec that no longer fits the semantic layer is skipped too.

**One query per level**, each grouped by its levels' dimensions and the time grain, so a
level's numbers never depend on a deeper level being complete. A level cut at the row cap,
or one that would take the series past FORECAST_MAX_SERIES, is dropped with the deeper ones
(the set is ``partial``; the total alone ``failed``): a forecast of half the cities would be
worse than none.

**Gaps.** A node starts at its first period with data (``first``); before it the values are
None (it didn't exist yet, not zero). After it, a period with no row is a gap: 0 for a sum or
count (nothing happened), None for anything else (unknown). ``gaps`` lists them either way. A
node with fewer than ``min_history`` periods from its first is ``short``: too little for a
model, so P8.2 falls back to the baseline. Rows with no date are left out, and counted.

**Coherence.** Each level's nodes are checked against their parents: the largest relative
difference between a parent and the sum of its children in any period is ``incoherence``
(0 when every level adds up; rows with an unset dimension are children of their own, so they
count). More than FORECAST_COHERENCE_TOLERANCE is noted: the levels disagree and
reconciliation will move the numbers.
"""

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal, Protocol, Self

import yaml
from pydantic import ConfigDict, Field, NonNegativeInt, ValidationError, model_validator

from harness.core import (
    Aggregation,
    CoreModel,
    Dimension,
    DimensionType,
    Filter,
    Granularity,
    HarnessError,
    Metric,
    QueryIR,
    QueryResult,
    RelativeRange,
    Scalar,
    SemanticModel,
    TimeWindow,
)
from harness.observability import Tracer
from harness.query import periods, resolve_period, validate_ir

ADDITIVE = frozenset({Aggregation.SUM, Aggregation.COUNT})
MAX_LEVELS = 3


class ForecastError(HarnessError):
    """The series file can't be loaded, or a series isn't known."""


# ------------------------------------------------------------------ the port


class SeriesRows(Protocol):
    """A query's result, keyed by member."""

    @property
    def keys(self) -> Sequence[str]:
        """The result's columns as members, in order."""
        ...

    @property
    def result(self) -> QueryResult: ...


class SeriesRunner(Protocol):
    async def run(self, ir: QueryIR) -> SeriesRows:
        """Run ``ir`` as the forecast runner's principal."""
        ...


# ------------------------------------------------------------------ specs


class _Strict(CoreModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SeriesSpec(_Strict):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$")
    title: str = Field(min_length=1)
    """What is forecast, as a noun: "Weekly revenue"."""
    domain: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    metric: str
    time: str
    """The metric's time dimension."""
    granularity: Granularity
    lookback: int = Field(ge=4, le=1100)
    """Complete periods of history read (the current, partial one never is)."""
    hierarchy: tuple[str, ...] = Field(default=(), max_length=MAX_LEVELS)
    """Dimensions from coarse to fine; the total is always level 0."""
    filters: tuple[Filter, ...] = ()
    season: int = Field(default=1, ge=1, le=366)
    """Periods per cycle: 52 for weekly data with a yearly pattern, 7 for daily by weekday."""
    min_history: int = Field(default=8, ge=3)
    """Periods a node needs from its first with data to be modelled; fewer: ``short``."""

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if len(set(self.hierarchy)) != len(self.hierarchy):
            raise ValueError("a dimension appears twice in the hierarchy")
        if self.time in self.hierarchy:
            raise ValueError("the time dimension can't be a hierarchy level")
        if self.lookback < self.min_history:
            raise ValueError("lookback is shorter than min_history")
        return self

    @property
    def levels(self) -> int:
        """Levels including the total."""
        return len(self.hierarchy) + 1

    def query(self, level: int) -> QueryIR:
        """The metric for every node of ``level``, by period."""
        return QueryIR(
            metrics=(self.metric,),
            dimensions=self.hierarchy[:level],
            filters=self.filters,
            time=TimeWindow(
                dimension=self.time,
                period=RelativeRange(unit=self.granularity, count=self.lookback),
                granularity=self.granularity,
            ),
        )


class SeriesFile(_Strict):
    version: int = Field(ge=1)
    series: tuple[SeriesSpec, ...] = ()


def load_series(path: Path) -> tuple[str, tuple[SeriesSpec, ...]]:
    """(version, specs) from ``path``: ``v<version>@<content hash>``. A missing or bad file,
    or an id used twice, is a ``ForecastError``."""
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise ForecastError(f"the series file {path} can't be read: {exc.strerror}") from exc
    try:
        parsed = SeriesFile.model_validate(yaml.safe_load(content) or {})
    except yaml.YAMLError as exc:
        raise ForecastError(f"{path} isn't valid YAML: {exc}") from exc
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()
        )
        raise ForecastError(f"{path} is malformed: {details}") from exc
    ids = [s.id for s in parsed.series]
    if dupes := sorted({i for i in ids if ids.count(i) > 1}):
        raise ForecastError(f"series ids used more than once: {', '.join(dupes)}")
    version = f"v{parsed.version}@{hashlib.sha256(content).hexdigest()[:12]}"
    return version, parsed.series


def fit(spec: SeriesSpec, model: SemanticModel, *, max_rows: int) -> list[str]:
    """What stops ``spec`` being built against ``model`` (empty: it fits)."""
    problems = [
        i.message
        for i in validate_ir(spec.query(len(spec.hierarchy)), model, max_rows=max_rows)
        if i.severity == "error"
    ]
    metric = model.resolve(spec.metric)
    if isinstance(metric, Metric):
        if not metric.certified:
            entity = model.entity(spec.metric.split(".", 1)[0])
            owner = entity.domain if entity is not None else "its"
            problems.append(
                f"{spec.metric} isn't certified; a {owner} Domain Head certifies it first"
            )
        if spec.hierarchy and metric.aggregation not in ADDITIVE:
            problems.append(
                f"{spec.metric} is {metric.aggregation.value}, so its children don't add up to "
                "their parent: a hierarchy needs a sum or count"
            )
    for member in spec.hierarchy:
        dimension = model.resolve(member)
        if isinstance(dimension, Dimension) and dimension.type is DimensionType.TIME:
            problems.append(f"{member} is a time dimension, so it can't be a hierarchy level")
    return problems


# ------------------------------------------------------------------ the result

NodeKey = tuple[tuple[str, Scalar | None], ...]
"""A node's path from the total: ((dimension, value), ...); () is the total."""


class SeriesNode(CoreModel):
    key: NodeKey
    level: NonNegativeInt
    values: tuple[float | None, ...]
    """One per period of the set: None before ``first`` and, for a non-additive metric, in a
    gap."""
    first: int | None
    """The first period with data; None: no data in the window at all."""
    last: int | None
    gaps: tuple[int, ...] = ()
    """Periods after ``first`` with no row (0 for a sum or count, None otherwise)."""
    short: bool
    """Fewer than ``min_history`` periods from ``first``: too little to model."""

    @property
    def parent(self) -> NodeKey | None:
        return self.key[:-1] if self.key else None

    @property
    def history(self) -> tuple[float | None, ...]:
        """The values from the first period with data."""
        return () if self.first is None else self.values[self.first :]

    @property
    def label(self) -> str:
        return (
            ", ".join(
                f"{_words(member)} {'not set' if value is None else value}"
                for member, value in self.key
            )
            or "overall"
        )


SetStatus = Literal["ok", "partial", "empty", "skipped", "failed"]


class SeriesSet(CoreModel):
    """One spec built: a node per segment at every level it reached."""

    spec_id: str
    title: str
    domain: str
    metric: str
    granularity: Granularity
    season: int
    version: str
    """``<spec id>@<file version>``."""
    status: SetStatus
    periods: tuple[date, ...] = ()
    """The start of every period read, oldest first."""
    additive: bool = True
    levels: tuple[str, ...] = ()
    """The hierarchy dimensions built (fewer than the spec's when ``partial``)."""
    nodes: tuple[SeriesNode, ...] = ()
    """Level by level, each level sorted by key."""
    incoherence: float = 0.0
    """Largest relative gap between a parent and its children's sum in any period."""
    undated_rows: NonNegativeInt = 0
    notes: tuple[str, ...] = ()

    def node(self, key: NodeKey) -> SeriesNode | None:
        return next((n for n in self.nodes if n.key == key), None)

    def children(self, key: NodeKey) -> tuple[SeriesNode, ...]:
        return tuple(n for n in self.nodes if n.parent == key)

    def level(self, level: int) -> tuple[SeriesNode, ...]:
        return tuple(n for n in self.nodes if n.level == level)


# ------------------------------------------------------------------ assembly


def _words(member: str) -> str:
    return member.split(".", 1)[1].replace("_", " ")


def _bucket(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


@dataclass(frozen=True)
class Level:
    """One level's nodes, and how many rows had no period."""

    nodes: tuple[SeriesNode, ...]
    undated: int


def assemble(
    spec: SeriesSpec,
    level: int,
    keys: Sequence[str],
    rows: Sequence[Sequence[Any]],
    buckets: Sequence[date],
    *,
    additive: bool,
) -> Level:
    """``level``'s nodes from its query's rows over ``buckets``."""
    dims = spec.hierarchy[:level]
    time_key = f"{spec.time}.{spec.granularity.value}"
    at = {b: i for i, b in enumerate(buckets)}
    raw: dict[NodeKey, list[float | None]] = {}
    seen: dict[NodeKey, set[int]] = {}
    undated = 0
    for values in rows:
        row = dict(zip(keys, values, strict=True))
        bucket = _bucket(row.get(time_key))
        if bucket is None:
            undated += 1
            continue
        index = at.get(bucket)
        if index is None:
            continue
        key: NodeKey = tuple((d, row.get(d)) for d in dims)
        series = raw.setdefault(key, [None] * len(buckets))
        value = row.get(spec.metric)
        number = None if value is None else float(value)
        previous = series[index]
        if additive and number is not None and previous is not None:
            number += previous  # the same node and period twice: a sum adds up
        series[index] = number
        if number is not None:
            seen.setdefault(key, set()).add(index)
    if not raw and level == 0:
        raw[()] = [None] * len(buckets)
    nodes = []
    for key in sorted(raw, key=_sort_key):
        present = sorted(seen.get(key, ()))
        first = present[0] if present else None
        last = present[-1] if present else None
        values = raw[key]
        gaps: list[int] = []
        if first is not None:
            for i in range(first, len(buckets)):
                if values[i] is None:
                    gaps.append(i)
                    if additive:
                        values[i] = 0.0
        length = 0 if first is None else len(buckets) - first
        nodes.append(
            SeriesNode(
                key=key,
                level=level,
                values=tuple(values),
                first=first,
                last=last,
                gaps=tuple(gaps),
                short=length < spec.min_history,
            )
        )
    return Level(nodes=tuple(nodes), undated=undated)


def _sort_key(key: NodeKey) -> tuple[tuple[int, str], ...]:
    """Unset values last, the rest in text order (values of one dimension may mix types)."""
    return tuple((1, "") if value is None else (0, str(value)) for _, value in key)


def incoherence(parents: Sequence[SeriesNode], children: Sequence[SeriesNode]) -> float:
    """The largest relative gap, in any period, between a parent and the sum of its
    children (a value of None counts as 0)."""
    sums: dict[NodeKey, list[float]] = {}
    for child in children:
        total = sums.setdefault(child.key[:-1], [0.0] * len(child.values))
        for i, value in enumerate(child.values):
            total[i] += value or 0.0
    worst = 0.0
    for parent in parents:
        total = sums.get(parent.key, [0.0] * len(parent.values))
        for i, value in enumerate(parent.values):
            expected = value or 0.0
            gap = abs(expected - total[i])
            if gap:
                worst = max(worst, gap / max(abs(expected), abs(total[i])))
    return worst


# ------------------------------------------------------------------ the builder


class SeriesBuilder:
    def __init__(
        self,
        specs: Sequence[SeriesSpec],
        version: str,
        runner: SeriesRunner,
        *,
        today: Callable[[], date],
        max_rows: int,
        max_series: int,
        tolerance: float,
        tracer: Tracer | None = None,
    ) -> None:
        """``today`` returns the date periods count back from (``Planner.today``)."""
        self.specs = tuple(specs)
        self.version = version
        self._runner = runner
        self._today = today
        self._max_rows = max_rows
        self._max_series = max_series
        self._tolerance = tolerance
        self._tracer = tracer or Tracer("forecast")

    def spec(self, spec_id: str) -> SeriesSpec:
        found = next((s for s in self.specs if s.id == spec_id), None)
        if found is None:
            raise ForecastError(f"no forecast series {spec_id!r}")
        return found

    async def build(self, model: SemanticModel) -> list[SeriesSet]:
        return [await self.build_one(spec, model) for spec in self.specs]

    async def build_one(self, spec: SeriesSpec, model: SemanticModel) -> SeriesSet:
        with self._tracer.stage("series", attributes={"t2s.forecast.series_id": spec.id}) as span:
            built = await self._build(spec, model)
            span.set_attribute("t2s.forecast.status", built.status)
            span.set_attribute("t2s.forecast.nodes", len(built.nodes))
            return built

    async def _build(self, spec: SeriesSpec, model: SemanticModel) -> SeriesSet:
        head: dict[str, Any] = {
            "spec_id": spec.id,
            "title": spec.title,
            "domain": spec.domain,
            "metric": spec.metric,
            "granularity": spec.granularity,
            "season": spec.season,
            "version": f"{spec.id}@{self.version}",
        }
        if problems := fit(spec, model, max_rows=self._max_rows):
            return SeriesSet(**head, status="skipped", notes=tuple(problems))
        metric = model.resolve(spec.metric)
        additive = isinstance(metric, Metric) and metric.aggregation in ADDITIVE
        start, end = resolve_period(
            RelativeRange(unit=spec.granularity, count=spec.lookback), self._today()
        )
        buckets = periods(start, end, spec.granularity)
        built: list[Level] = []
        notes: list[str] = []
        count = 0
        for level in range(spec.levels):
            name = "the total" if level == 0 else f"level {level} ({spec.hierarchy[level - 1]})"
            try:
                rows = await self._runner.run(spec.query(level))
            except HarnessError as exc:
                notes.append(f"{name} failed: {exc}")
                break
            if rows.result.truncated:
                notes.append(f"{name} was cut at the row cap, so it and deeper levels are left out")
                break
            assembled = assemble(
                spec, level, rows.keys, rows.result.rows, buckets, additive=additive
            )
            if count + len(assembled.nodes) > self._max_series:
                notes.append(
                    f"{name} would make {count + len(assembled.nodes)} series, past the "
                    f"{self._max_series} allowed, so it and deeper levels are left out"
                )
                break
            built.append(assembled)
            count += len(assembled.nodes)
        if not built:
            return SeriesSet(
                **head,
                status="failed",
                periods=tuple(buckets),
                additive=additive,
                notes=tuple(notes),
            )
        worst = 0.0
        for upper, lower in pairwise(built):
            worst = max(worst, incoherence(upper.nodes, lower.nodes))
        if worst > self._tolerance:
            notes.append(
                f"the levels disagree by up to {worst:.2%} in a period; reconciliation will "
                "move the numbers"
            )
        undated = built[0].undated  # every level reads the same rows
        if undated:
            notes.append(f"{undated} rows had no {_words(spec.time)} and are left out")
        nodes = tuple(n for level in built for n in level.nodes)
        status: SetStatus
        if all(n.first is None for n in nodes):
            status = "empty"
            notes.append("no data in the window")
        else:
            status = "partial" if len(built) < spec.levels else "ok"
        return SeriesSet(
            **head,
            status=status,
            periods=tuple(buckets),
            additive=additive,
            levels=spec.hierarchy[: len(built) - 1],
            nodes=nodes,
            incoherence=worst,
            undated_rows=undated,
            notes=tuple(notes),
        )
