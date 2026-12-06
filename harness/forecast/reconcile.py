"""Hierarchical reconciliation (P8.4): forecasts made node by node don't add up (the cities'
forecasts don't sum to their state's), so they are adjusted until every parent equals the sum
of its children, moving the least-trusted forecasts most.

**The method** (``FORECAST_RECONCILE_METHOD``) is weighted least squares: find the coherent
numbers closest to the forecasts, where moving node *i* by *d* costs d² / wᵢ. With diagonal
weights this is MinT's WLS estimator; on a tree it has an exact two-pass solution, so nothing
is inverted:

1. **Up**: each node's estimate of its own total fuses its forecast (variance wᵢ) with the sum
   of its children's estimates (variance: the sum of theirs), weighting each by the inverse
   of its variance. A leaf's estimate is its forecast.
2. **Down**: the root keeps its fused estimate; each parent's final value is split among its
   children by moving each child from its estimate by its share of the children's variance
   times the gap: x_c = m_c + v_c / sum(v) * (x - sum(m)). A child with a tight forecast
   barely moves.

Weights, by method:

- ``wls_var`` (default): each node's backtest MSE (the chosen model's mean fold RMSE²), or,
  for a node that wasn't backtested, the forecast's residual variance;
- ``structural``: the number of bottom-level series under the node;
- ``ols``: equal;
- ``bottom_up``: the bottom level is kept as forecast and every parent becomes the sum of its
  children.

The same weights apply at every step ahead. A node with no data in the window is a fixed 0.

**Never negative.** When the history can't go negative (every node's forecast floored at 0),
a node the adjustment pushes below 0 is fixed at 0 and the tree solved again, until none is.

**Intervals** keep each node's width and move with its point (clamped at 0 for non-negative
series). They are each model's own intervals around a coherent centre, not intervals of the
coherent forecast; P8.5 widens them from backtest error.
"""

from collections.abc import Mapping, Sequence
from typing import Any, Literal

from pydantic import Field, NonNegativeInt

from harness.core import CoreModel
from harness.forecast.backtest import NodeForecast, SetForecast
from harness.forecast.models import Interval
from harness.forecast.series import NodeKey
from harness.observability import Tracer

Method = Literal["wls_var", "structural", "ols", "bottom_up"]
TIGHT = 1e-12
"""Relative variance of a value that must not move (a fixed 0, a kept bottom level)."""


class ReconciledNode(CoreModel):
    key: NodeKey
    level: NonNegativeInt
    label: str
    model: str
    """The model behind the base forecast ('none' for a node without data)."""
    base: tuple[float, ...]
    """The node's own forecast."""
    point: tuple[float, ...]
    """The coherent forecast."""
    intervals: tuple[Interval, ...] = ()
    weight: float
    """Its variance in the reconciliation: larger moves more."""
    adjustment: float
    """Largest move in any period, relative to the base (0 when unchanged)."""
    fixed_at_zero: tuple[int, ...] = ()
    """Periods held at 0 because the adjustment would have made them negative."""


class ReconciledSet(CoreModel):
    spec_id: str
    version: str
    method: Method
    horizon: NonNegativeInt
    nodes: tuple[ReconciledNode, ...] = ()
    incoherence_before: float = 0.0
    """Largest relative gap between a parent and its children's sum, before."""
    incoherence_after: float = 0.0
    notes: tuple[str, ...] = Field(default_factory=tuple)

    def node(self, key: NodeKey) -> ReconciledNode | None:
        return next((n for n in self.nodes if n.key == key), None)


# ------------------------------------------------------------------ the tree maths


def gap(values: Mapping[NodeKey, Sequence[float]]) -> float:
    """Largest relative gap, in any period, between a parent and its children's sum."""
    children: dict[NodeKey, list[NodeKey]] = {}
    for key in values:
        if key:
            children.setdefault(key[:-1], []).append(key)
    worst = 0.0
    for parent, kids in children.items():
        if parent not in values:
            continue
        for h, own in enumerate(values[parent]):
            total = sum(values[k][h] for k in kids)
            diff = abs(own - total)
            if diff > 1e-9 * max(1.0, abs(own), abs(total)):
                worst = max(worst, diff / max(abs(own), abs(total)))
    return worst


def reconcile_step(
    base: dict[NodeKey, float], weights: dict[NodeKey, float]
) -> dict[NodeKey, float]:
    """The WLS-coherent values for one period: every parent = the sum of its children."""
    children: dict[NodeKey, list[NodeKey]] = {key: [] for key in base}
    for key in base:
        if key and key[:-1] in children:
            children[key[:-1]].append(key)
    roots = [k for k in base if not k or k[:-1] not in base]
    est: dict[NodeKey, tuple[float, float]] = {}

    def up(key: NodeKey) -> tuple[float, float]:
        own, w = base[key], weights[key]
        kids = children[key]
        if kids:
            sums = [up(k) for k in kids]
            s, v = sum(m for m, _ in sums), sum(var for _, var in sums)
            if w <= 0 or v <= 0:
                fused = (own, 0.0) if w <= 0 else (s, 0.0)
            else:
                var = 1 / (1 / w + 1 / v)
                fused = (var * (own / w + s / v), var)
        else:
            fused = (own, w)
        est[key] = fused
        return fused

    out: dict[NodeKey, float] = {}

    def down(key: NodeKey, value: float) -> None:
        out[key] = value
        kids = children[key]
        if not kids:
            return
        total_m = sum(est[k][0] for k in kids)
        total_v = sum(est[k][1] for k in kids)
        for k in kids:
            m, v = est[k]
            share = v / total_v if total_v > 0 else 1 / len(kids)
            down(k, m + share * (value - total_m))

    for root in roots:
        down(root, up(root)[0])
    return out


# ------------------------------------------------------------------ the reconciler


def _leaves(key: NodeKey, keys: Sequence[NodeKey]) -> int:
    below = [k for k in keys if len(k) > len(key) and k[: len(key)] == key]
    if not below:
        return 1
    deepest = max(len(k) for k in below)
    return sum(1 for k in below if len(k) == deepest) or 1


def _variance(node: NodeForecast) -> float:
    sel = node.selection
    if sel is None:
        return 0.0
    score = sel.score(sel.chosen)
    if sel.backtested and score is not None and score.folds:
        return sum(f.rmse**2 for f in score.folds) / len(score.folds)
    return sel.forecast.residual_sd**2


class Reconciler:
    def __init__(self, method: Method, *, tracer: Tracer | None = None) -> None:
        self.method = method
        self._tracer = tracer or Tracer("forecast")

    def reconcile(self, forecast: SetForecast) -> ReconciledSet:
        with self._tracer.stage(
            "reconcile",
            attributes={
                "t2s.forecast.series_id": forecast.spec_id,
                "t2s.forecast.method": self.method,
            },
        ) as span:
            result = self._reconcile(forecast)
            span.set_attribute("t2s.forecast.incoherence_before", result.incoherence_before)
            return result

    def _reconcile(self, forecast: SetForecast) -> ReconciledSet:
        head: dict[str, Any] = {
            "spec_id": forecast.spec_id,
            "version": forecast.version,
            "method": self.method,
            "horizon": forecast.horizon,
        }
        h = forecast.horizon
        nodes = [n for n in forecast.nodes if n.selection is not None or n.skipped]
        if not nodes or h == 0:
            return ReconciledSet(**head, notes=("nothing to reconcile",))
        keys = [n.key for n in nodes]
        base = {
            n.key: (list(n.selection.forecast.point) if n.selection else [0.0] * h) for n in nodes
        }
        scale = max((abs(v) for vals in base.values() for v in vals), default=1.0) or 1.0
        tight = TIGHT * scale**2
        deepest = max(len(k) for k in keys)
        weights: dict[NodeKey, float] = {}
        for n in nodes:
            if n.selection is None:
                weights[n.key] = 0.0
            elif self.method == "wls_var":
                weights[n.key] = max(_variance(n), tight)
            elif self.method == "structural":
                weights[n.key] = float(_leaves(n.key, keys))
            elif self.method == "ols":
                weights[n.key] = 1.0
            else:  # bottom_up: the bottom level can't move, parents give way entirely
                weights[n.key] = 0.0 if len(n.key) == deepest else 1.0
        nonnegative = all(
            min(n.selection.forecast.point, default=0.0) >= 0 for n in nodes if n.selection
        )
        fixed: dict[NodeKey, list[int]] = {k: [] for k in keys}
        out: dict[NodeKey, list[float]] = {k: [0.0] * h for k in keys}
        for step in range(h):
            b = {k: base[k][step] for k in keys}
            w = dict(weights)
            for _ in range(len(keys) + 1):
                values = reconcile_step(b, w)
                floor = -1e-9 * scale
                negative = [k for k, v in values.items() if v < floor] if nonnegative else []
                if not negative:
                    break
                for k in negative:
                    b[k], w[k] = 0.0, 0.0
                    fixed[k].append(step)
            for k in keys:
                out[k][step] = max(0.0, values[k]) if nonnegative else values[k]
        notes = []
        if any(fixed.values()):
            notes.append(
                f"{sum(1 for v in fixed.values() if v)} nodes held at 0 where the adjustment "
                "would have made them negative"
            )
        if self.method == "wls_var" and any(
            n.selection and not n.selection.backtested for n in nodes
        ):
            notes.append("nodes without a backtest are weighted by their residual variance")
        return ReconciledSet(
            **head,
            nodes=tuple(
                self._node(n, base[n.key], out[n.key], weights[n.key], fixed[n.key], nonnegative)
                for n in nodes
            ),
            incoherence_before=gap(base),
            incoherence_after=gap(out),
            notes=tuple(notes),
        )

    @staticmethod
    def _node(
        n: NodeForecast,
        base: list[float],
        point: list[float],
        weight: float,
        fixed: list[int],
        nonnegative: bool,
    ) -> ReconciledNode:
        shift = [p - b for p, b in zip(point, base, strict=True)]
        intervals: list[Interval] = []
        if n.selection is not None:
            for i in n.selection.forecast.intervals:
                lower = [lo + d for lo, d in zip(i.lower, shift, strict=True)]
                upper = [up + d for up, d in zip(i.upper, shift, strict=True)]
                if nonnegative:
                    lower, upper = [max(0.0, v) for v in lower], [max(0.0, v) for v in upper]
                intervals.append(Interval(level=i.level, lower=tuple(lower), upper=tuple(upper)))
        moves = [
            abs(d) / abs(b) if b else (1.0 if d else 0.0)  # from nothing: a whole move
            for d, b in zip(shift, base, strict=True)
        ]
        return ReconciledNode(
            key=n.key,
            level=n.level,
            label=n.label,
            model=n.selection.chosen if n.selection else "none",
            base=tuple(base),
            point=tuple(point),
            intervals=tuple(intervals),
            weight=weight,
            adjustment=max(moves, default=0.0),
            fixed_at_zero=tuple(fixed),
        )
