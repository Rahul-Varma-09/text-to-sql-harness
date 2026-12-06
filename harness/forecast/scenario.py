"""Scenario runner (P8.6): change something, recompute, and see what moves against the
published forecast.

A **scenario** is a list of adjustments, each naming a series by its segment (the hierarchy's
dimensions from the top: ``{}`` is the total, ``{customers.state: KA}`` a state,
``{customers.state: KA, customers.city: Bengaluru}`` a city) and, where it applies, the
periods it covers (``start`` and ``end``, period start dates; both optional).

Two kinds:

- **Recomputed** (they change what a model sees):
  - ``exclude_history``: treat the series' history from ``start`` to ``end`` as missing (an
    outlier, a one-off promotion), then select a model for it again on what's left. It
    applies to the series named only: name its parents too to exclude the period there.
  - ``model``: publish ``model`` for the series, fitted on its whole history, past the gate.

  Either re-runs the gate and reconciliation for the whole set, from the stored run: the
  warehouse isn't queried again.
- **Applied** to the published numbers (what someone believes will be different):
  - ``scale``: multiply by (1 + ``value``): 0.1 is +10%;
  - ``shift``: add ``value`` in each period;
  - ``trend``: grow by ``value`` per period, compounding from ``start``.

  The change is added to the series and to every series above it, and split among the
  series below it by their share of it, so totals still add up and sibling series don't
  move: "Bengaluru +10%" raises Karnataka and the total by the same amount and leaves Mysuru
  alone. Intervals move with the point. Adjustments apply in the order given.

The result is the scenario's published forecast and, per series, the change against the base
in each period and over the horizon.
"""

from collections.abc import Mapping, Sequence
from datetime import date
from typing import Literal, Self

from pydantic import ConfigDict, Field, model_validator

from harness.core import CoreModel, HarnessError, Scalar
from harness.forecast.backtest import Backtester, NodeForecast
from harness.forecast.models import Interval, NotEnoughHistoryError
from harness.forecast.publish import ForecastRun, PublishedForecast, PublishedNode, Publisher
from harness.forecast.series import NodeKey
from harness.observability import Tracer

Kind = Literal["scale", "shift", "trend", "exclude_history", "model"]
APPLIED = frozenset({"scale", "shift", "trend"})


class ScenarioError(HarnessError):
    """The scenario names something the forecast doesn't have, or can't be computed."""


class Adjustment(CoreModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Kind
    segment: dict[str, Scalar | None] = Field(default_factory=dict)
    """The series: hierarchy dimension -> value, from the top ({} is the total)."""
    value: float | None = None
    """scale: the fraction to add (0.1 = +10%); shift: the amount per period; trend: the
    growth per period."""
    model: str | None = None
    start: date | None = None
    end: date | None = None

    @model_validator(mode="after")
    def _fits(self) -> Self:
        if self.kind in APPLIED and self.value is None:
            raise ValueError(f"{self.kind} needs a value")
        if self.kind == "scale" and self.value is not None and self.value <= -1:
            raise ValueError("scale can't take a series to zero or below (value > -1)")
        if self.kind == "model" and not self.model:
            raise ValueError("model needs the model's name")
        if self.kind == "exclude_history" and self.start is None:
            raise ValueError("exclude_history needs a start")
        if self.start and self.end and self.end < self.start:
            raise ValueError("end is before start")
        return self


class Scenario(CoreModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=80)
    description: str = ""
    adjustments: tuple[Adjustment, ...] = Field(min_length=1)


class NodeDelta(CoreModel):
    key: NodeKey
    level: int
    label: str
    base: tuple[float, ...]
    scenario: tuple[float, ...]
    delta: tuple[float, ...]
    total_delta: float
    """Change summed over the horizon."""
    change: float | None
    """total_delta over the base's total (None when the base is 0)."""
    model: str
    base_model: str


class ScenarioResult(CoreModel):
    scenario: Scenario
    spec_id: str
    periods: tuple[date, ...]
    published: PublishedForecast
    deltas: tuple[NodeDelta, ...]
    notes: tuple[str, ...] = ()

    def delta(self, key: NodeKey) -> NodeDelta | None:
        return next((d for d in self.deltas if d.key == key), None)

    @property
    def moved(self) -> tuple[NodeDelta, ...]:
        return tuple(d for d in self.deltas if any(abs(x) > 1e-9 for x in d.delta))


def _key(segment: Mapping[str, Scalar | None], hierarchy: Sequence[str]) -> NodeKey:
    if unknown := sorted(set(segment) - set(hierarchy)):
        raise ScenarioError(f"not a level of this forecast's hierarchy: {', '.join(unknown)}")
    depth = len(segment)
    if set(segment) != set(hierarchy[:depth]):
        raise ScenarioError(
            "a segment names the hierarchy from the top: " + ", ".join(hierarchy[: max(depth, 1)])
        )
    return tuple((d, segment[d]) for d in hierarchy[:depth])


def _window(periods: Sequence[date], start: date | None, end: date | None, what: str) -> range:
    if start is not None and start not in periods:
        raise ScenarioError(f"{start.isoformat()} doesn't start a {what} period")
    if end is not None and end not in periods:
        raise ScenarioError(f"{end.isoformat()} doesn't start a {what} period")
    first = periods.index(start) if start is not None else 0
    last = periods.index(end) if end is not None else len(periods) - 1
    return range(first, last + 1)


class ScenarioRunner:
    def __init__(
        self,
        backtester: Backtester,
        publisher: Publisher,
        *,
        max_adjustments: int,
        tracer: Tracer | None = None,
    ) -> None:
        self.backtester = backtester
        self.publisher = publisher
        self.max_adjustments = max_adjustments
        self._tracer = tracer or Tracer("forecast")

    def run(self, base: ForecastRun, scenario: Scenario) -> ScenarioResult:
        with self._tracer.stage(
            "scenario",
            attributes={
                "t2s.forecast.series_id": base.spec.id,
                "t2s.forecast.adjustments": len(scenario.adjustments),
            },
        ) as span:
            result = self._run(base, scenario)
            span.set_attribute("t2s.forecast.moved", len(result.moved))
            return result

    def _run(self, base: ForecastRun, scenario: Scenario) -> ScenarioResult:
        if len(scenario.adjustments) > self.max_adjustments:
            raise ScenarioError(f"at most {self.max_adjustments} adjustments in a scenario")
        published = base.published
        if not published.nodes:
            raise ScenarioError(f"{base.spec.id} has no published forecast to change")
        keyed = [(a, _key(a.segment, base.spec.hierarchy)) for a in scenario.adjustments]
        known = {n.key for n in published.nodes}
        for _, key in keyed:
            if key not in known:
                where = ", ".join(f"{d.split('.', 1)[1]} {v}" for d, v in key) or "the total"
                raise ScenarioError(f"no forecast series for {where}")
        notes: list[str] = []
        recompute = [(a, k) for a, k in keyed if a.kind not in APPLIED]
        if recompute:
            published = self._recompute(base, recompute, notes)
        for adjustment, key in keyed:
            if adjustment.kind in APPLIED:
                published = self._apply(published, adjustment, key)
        base_nodes = {n.key: n for n in base.published.nodes}
        deltas = []
        for n in published.nodes:
            b = base_nodes[n.key]
            delta = tuple(s - p for s, p in zip(n.point, b.point, strict=True))
            total = sum(delta)
            base_total = sum(b.point)
            deltas.append(
                NodeDelta(
                    key=n.key,
                    level=n.level,
                    label=n.label,
                    base=b.point,
                    scenario=n.point,
                    delta=delta,
                    total_delta=total,
                    change=total / base_total if base_total else None,
                    model=n.model,
                    base_model=b.model,
                )
            )
        if any(min(n.point, default=0) < 0 for n in published.nodes) and all(
            min(n.point, default=0) >= 0 for n in base.published.nodes
        ):
            notes.append("the scenario takes some series below zero")
        return ScenarioResult(
            scenario=scenario,
            spec_id=base.spec.id,
            periods=published.periods,
            published=published,
            deltas=tuple(deltas),
            notes=tuple(notes),
        )

    # -------------------------------------------------------------- recomputed

    def _recompute(
        self, base: ForecastRun, adjustments: list[tuple[Adjustment, NodeKey]], notes: list[str]
    ) -> PublishedForecast:
        built = {n.key: n for n in base.built.nodes}
        histories = {k: list(n.values) for k, n in built.items()}
        forced: dict[NodeKey, str] = {}
        touched: set[NodeKey] = set()
        for adjustment, key in adjustments:
            if adjustment.kind == "exclude_history":
                window = _window(base.built.periods, adjustment.start, adjustment.end, "history")
                for i in window:
                    histories[key][i] = None
                touched.add(key)
                notes.append(
                    f"{len(window)} periods of history left out for {built[key].label}; "
                    "series above it keep theirs"
                )
            else:
                forced[key] = adjustment.model or ""
                touched.add(key)
        horizon = base.selected.horizon
        season = base.built.season
        nodes: list[NodeForecast] = []
        for node in base.selected.nodes:
            if node.key not in touched or node.selection is None:
                nodes.append(node)
                continue
            source = built[node.key]
            history = histories[node.key][source.first :] if source.first is not None else []
            try:
                selection = self.backtester.select(
                    history, season=season, horizon=horizon, short=source.short
                )
                if node.key in forced:
                    name = forced[node.key]
                    selection = selection.model_copy(
                        update={
                            "chosen": name,
                            "forecast": self.backtester.forecast_with(
                                name, history, season=season, horizon=horizon
                            ),
                        }
                    )
            except (NotEnoughHistoryError, ValueError) as exc:
                raise ScenarioError(f"{source.label}: {exc}") from exc
            nodes.append(node.model_copy(update={"selection": selection}))
        selected = base.selected.model_copy(update={"nodes": tuple(nodes)})
        return self.publisher.publish(selected, base.spec, force=forced)

    # -------------------------------------------------------------- applied

    def _apply(
        self, published: PublishedForecast, adjustment: Adjustment, key: NodeKey
    ) -> PublishedForecast:
        nodes = {n.key: n for n in published.nodes}
        window = _window(published.periods, adjustment.start, adjustment.end, "forecast")
        point = nodes[key].point
        value = adjustment.value or 0.0
        delta = [0.0] * len(point)
        for step, h in enumerate(window):
            match adjustment.kind:
                case "scale":
                    delta[h] = point[h] * value
                case "shift":
                    delta[h] = value
                case "trend":
                    delta[h] = point[h] * ((1 + value) ** (step + 1) - 1)
        moves: dict[NodeKey, list[float]] = {}
        for depth in range(len(key)):  # every series above it moves by the same amount
            moves[key[:depth]] = delta
        self._spread(nodes, key, delta, moves)
        updated = []
        for n in published.nodes:
            d = moves.get(n.key)
            updated.append(_moved(n, d) if d is not None else n)
        return published.model_copy(update={"nodes": tuple(updated)})

    @staticmethod
    def _spread(
        nodes: Mapping[NodeKey, PublishedNode],
        key: NodeKey,
        delta: list[float],
        moves: dict[NodeKey, list[float]],
    ) -> None:
        """``key`` moves by ``delta``; its children by their share of it, and so on down."""
        moves[key] = delta
        children = [n for k, n in nodes.items() if len(k) == len(key) + 1 and k[:-1] == key]
        if not children:
            return
        parent = nodes[key].point
        for child in children:
            share = [
                (child.point[h] / parent[h]) if parent[h] else 1 / len(children)
                for h in range(len(delta))
            ]
            ScenarioRunner._spread(
                nodes, child.key, [d * s for d, s in zip(delta, share, strict=True)], moves
            )


def _moved(node: PublishedNode, delta: Sequence[float]) -> PublishedNode:
    point = tuple(p + d for p, d in zip(node.point, delta, strict=True))
    intervals = tuple(
        Interval(
            level=i.level,
            lower=tuple(v + d for v, d in zip(i.lower, delta, strict=True)),
            upper=tuple(v + d for v, d in zip(i.upper, delta, strict=True)),
        )
        for i in node.intervals
    )
    return node.model_copy(update={"point": point, "intervals": intervals})
