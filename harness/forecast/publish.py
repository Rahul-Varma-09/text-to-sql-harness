"""Publish gate and prediction intervals (P8.5), and the forecast pipeline end to end.

**The gate** decides, per node, which forecast is published. The model the backtests chose
(P8.3) is published only if its mean MASE beats the baseline's (seasonal naive) by at least
``FORECAST_PUBLISH_MARGIN`` (0.05: 5% lower error). Otherwise the baseline is published,
**flagged**, with the reason: no model beat it, the winner's lead was within the margin, the
series is short, or the history too short to backtest. A forecast that isn't clearly better
than copying last season isn't worth the extra complexity.

**Intervals** come at the levels in ``FORECAST_INTERVALS``. A model's own intervals are
built from its in-sample residuals, which an overfitting model (gradient boosting) makes too
small. So each published forecast's intervals are widened by its backtest RMSE divided by
its in-sample residual spread: out-of-sample error is what the reader will meet. They are
never narrowed. A model with no in-sample error (a perfect fit) gets normal intervals of
plus or minus z * backtest RMSE instead. A forecast that wasn't backtested keeps its own.

**Order.** The gate runs before reconciliation (P8.4): switching a node to its baseline after
the numbers were made to add up would break them. So: build (P8.1), backtest and select
(P8.3), gate and widen, reconcile (P8.4), publish.
"""

import statistics
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any, Literal

from pydantic import AwareDatetime, Field, NonNegativeInt

from harness.core import Clock, CoreModel, Granularity, SemanticModel
from harness.forecast.backtest import BASELINE, Backtester, NodeForecast, Selection, SetForecast
from harness.forecast.models import Forecast, Interval
from harness.forecast.reconcile import Reconciler
from harness.forecast.series import NodeKey, SeriesBuilder, SeriesSet, SeriesSpec
from harness.observability import Tracer

# ------------------------------------------------------------------ the gate

IntervalSource = Literal["model", "widened", "backtest"]
"""The model's own intervals; those widened by backtest error; or built from backtest RMSE
alone (a model with no in-sample error)."""


class GateDecision(CoreModel):
    model: str
    """The model whose forecast is published."""
    fallback: bool
    """True when the baseline is published in place of a model (flagged)."""
    reason: str = ""
    mase: float | None = None
    """The published model's backtest MASE (None when not backtested)."""
    baseline_mase: float | None = None
    widen: float = 1.0
    """Factor the intervals were widened by from backtest error."""
    intervals: IntervalSource = "model"


def decide(selection: Selection, margin: float) -> GateDecision:
    """Which forecast to publish for one node."""
    base = selection.score(BASELINE)
    base_mase = base.mase if base is not None else None
    if not selection.backtested:
        why = next((n for n in selection.notes if "baseline is used" in n), "not backtested")
        return GateDecision(model=BASELINE, fallback=True, reason=why.split(":")[0])
    chosen = selection.score(selection.chosen)
    if selection.chosen == BASELINE or chosen is None or chosen.mase is None:
        return GateDecision(
            model=BASELINE,
            fallback=True,
            reason="no model beat the baseline in backtests",
            mase=base_mase,
            baseline_mase=base_mase,
        )
    if base_mase is None:
        return GateDecision(model=selection.chosen, fallback=False, mase=chosen.mase)
    if chosen.mase <= base_mase * (1 - margin):
        return GateDecision(
            model=selection.chosen, fallback=False, mase=chosen.mase, baseline_mase=base_mase
        )
    return GateDecision(
        model=BASELINE,
        fallback=True,
        reason=f"{selection.chosen} beat the baseline by less than {margin:.0%}",
        mase=base_mase,
        baseline_mase=base_mase,
    )


def backtest_rmse(selection: Selection, model: str) -> float | None:
    score = selection.score(model)
    if not selection.backtested or score is None or not score.folds:
        return None
    return statistics.fmean(f.rmse for f in score.folds)


def widen(
    forecast: Forecast, rmse: float | None, levels: Sequence[int], *, nonnegative: bool
) -> tuple[Forecast, float, IntervalSource]:
    """``forecast`` with intervals at ``levels`` scaled to its backtest error; the factor and
    where the intervals came from."""
    if rmse is None or rmse <= 0:
        return forecast, 1.0, "model"
    point = forecast.point
    if forecast.residual_sd <= 0 or not forecast.intervals:
        intervals = []
        for level in levels:
            z = statistics.NormalDist().inv_cdf(0.5 + level / 200)
            lower = [p - z * rmse for p in point]
            upper = [p + z * rmse for p in point]
            intervals.append(_interval(level, lower, upper, nonnegative))
        return forecast.model_copy(update={"intervals": tuple(intervals)}), 1.0, "backtest"
    factor = max(1.0, rmse / forecast.residual_sd)
    if factor == 1.0:
        return forecast, 1.0, "model"
    intervals = [
        _interval(
            i.level,
            [p - (p - lo) * factor for p, lo in zip(point, i.lower, strict=True)],
            [p + (up - p) * factor for p, up in zip(point, i.upper, strict=True)],
            nonnegative,
        )
        for i in forecast.intervals
    ]
    return forecast.model_copy(update={"intervals": tuple(intervals)}), factor, "widened"


def _interval(level: int, lower: list[float], upper: list[float], nonnegative: bool) -> Interval:
    if nonnegative:
        lower, upper = [max(0.0, v) for v in lower], [max(0.0, v) for v in upper]
    return Interval(level=level, lower=tuple(lower), upper=tuple(upper))


# ------------------------------------------------------------------ published forecasts


class PublishedNode(CoreModel):
    key: NodeKey
    level: NonNegativeInt
    label: str
    model: str
    """The published model ('none' for a node with no data: a fixed 0)."""
    label_model: str = ""
    """The fitted form, e.g. ETS(A,Ad,N)."""
    fallback: bool
    reason: str = ""
    point: tuple[float, ...]
    intervals: tuple[Interval, ...] = ()
    mase: float | None = None
    baseline_mase: float | None = None
    rmse: float | None = None
    """Mean backtest RMSE of the published model, in the metric's units."""
    coverage: dict[int, float] = Field(default_factory=dict)
    """Backtest coverage of the model's own intervals, before widening."""
    folds: NonNegativeInt = 0
    widen: float = 1.0
    intervals_from: IntervalSource = "model"
    adjustment: float = 0.0
    """How far reconciliation moved it (largest relative move in a period)."""


class PublishedForecast(CoreModel):
    spec_id: str
    title: str
    domain: str
    metric: str
    version: str
    granularity: Granularity
    status: str
    published_at: AwareDatetime
    periods: tuple[date, ...] = ()
    levels: tuple[int, ...] = ()
    reconcile_method: str = ""
    nodes: tuple[PublishedNode, ...] = ()
    notes: tuple[str, ...] = ()

    def node(self, key: NodeKey) -> PublishedNode | None:
        return next((n for n in self.nodes if n.key == key), None)

    @property
    def flagged(self) -> tuple[PublishedNode, ...]:
        return tuple(n for n in self.nodes if n.fallback)


class Publisher:
    """Gate, widen, reconcile and package one set's forecasts."""

    def __init__(
        self,
        reconciler: Reconciler,
        clock: Clock,
        *,
        margin: float,
        levels: Sequence[int],
        tracer: Tracer | None = None,
    ) -> None:
        self.reconciler = reconciler
        self.margin = margin
        self.levels = tuple(sorted(set(levels)))
        self._clock = clock
        self._tracer = tracer or Tracer("forecast")

    def gate(
        self, forecast: SetForecast, force: Mapping[NodeKey, str] | None = None
    ) -> tuple[SetForecast, dict[NodeKey, GateDecision]]:
        """The set with each node's published forecast in place, and the decisions. A node
        in ``force`` publishes its selection's forecast as that model, past the gate."""
        force = force or {}
        decisions: dict[NodeKey, GateDecision] = {}
        nodes: list[NodeForecast] = []
        for node in forecast.nodes:
            sel = node.selection
            if sel is None:
                nodes.append(node)
                continue
            if node.key in force:
                forced = sel.score(force[node.key])
                decision = GateDecision(
                    model=force[node.key],
                    fallback=False,
                    reason="forced by a scenario",
                    mase=forced.mase if forced is not None else None,
                    baseline_mase=(b.mase if (b := sel.score(BASELINE)) is not None else None),
                )
            else:
                decision = decide(sel, self.margin)
            chosen = sel.forecast if decision.model == sel.chosen else sel.baseline
            nonnegative = min(chosen.point, default=0.0) >= 0 and min(sel.baseline.point) >= 0
            widened, factor, source = widen(
                chosen, backtest_rmse(sel, decision.model), self.levels, nonnegative=nonnegative
            )
            decisions[node.key] = decision.model_copy(update={"widen": factor, "intervals": source})
            nodes.append(
                node.model_copy(
                    update={
                        "selection": sel.model_copy(
                            update={"chosen": decision.model, "forecast": widened}
                        )
                    }
                )
            )
        return forecast.model_copy(update={"nodes": tuple(nodes)}), decisions

    def publish(
        self,
        forecast: SetForecast,
        spec: SeriesSpec,
        *,
        force: Mapping[NodeKey, str] | None = None,
    ) -> PublishedForecast:
        with self._tracer.stage(
            "publish", attributes={"t2s.forecast.series_id": forecast.spec_id}
        ) as span:
            result = self._publish(forecast, spec, force or {})
            span.set_attribute("t2s.forecast.nodes", len(result.nodes))
            span.set_attribute("t2s.forecast.flagged", len(result.flagged))
            return result

    def _publish(
        self, forecast: SetForecast, spec: SeriesSpec, force: Mapping[NodeKey, str]
    ) -> PublishedForecast:
        head: dict[str, Any] = {
            "spec_id": spec.id,
            "title": spec.title,
            "domain": spec.domain,
            "metric": spec.metric,
            "version": forecast.version,
            "granularity": forecast.granularity,
            "status": forecast.status,
            "published_at": self._clock.now(),
            "periods": forecast.periods,
            "levels": self.levels,
        }
        if not forecast.nodes:
            return PublishedForecast(**head, notes=forecast.notes)
        gated, decisions = self.gate(forecast, force)
        reconciled = self.reconciler.reconcile(gated)
        by_key = {n.key: n for n in gated.nodes}
        nodes = []
        for r in reconciled.nodes:
            source = by_key[r.key]
            decision = decisions.get(r.key)
            sel = source.selection
            if decision is None or sel is None:
                nodes.append(
                    PublishedNode(
                        key=r.key,
                        level=r.level,
                        label=r.label,
                        model="none",
                        fallback=False,
                        reason=source.skipped,
                        point=r.point,
                    )
                )
                continue
            score = sel.score(decision.model) if sel.backtested else None
            nodes.append(
                PublishedNode(
                    key=r.key,
                    level=r.level,
                    label=r.label,
                    model=decision.model,
                    label_model=sel.forecast.label,
                    fallback=decision.fallback,
                    reason=decision.reason,
                    point=r.point,
                    intervals=r.intervals,
                    mase=decision.mase,
                    baseline_mase=decision.baseline_mase,
                    rmse=backtest_rmse(sel, decision.model),
                    coverage=dict(score.coverage) if score is not None else {},
                    folds=sel.folds,
                    widen=decision.widen,
                    intervals_from=decision.intervals,
                    adjustment=r.adjustment,
                )
            )
        flagged = sum(1 for n in nodes if n.fallback)
        notes = [*forecast.notes, *reconciled.notes]
        if flagged:
            notes.append(f"{flagged} of {len(decisions)} series publish the baseline, flagged")
        return PublishedForecast(
            **head,
            reconcile_method=reconciled.method,
            nodes=tuple(nodes),
            notes=tuple(notes),
        )


class ForecastRun(CoreModel):
    """One spec through the whole pipeline: what was built, selected and published."""

    spec: SeriesSpec
    built: SeriesSet
    selected: SetForecast
    published: PublishedForecast


class ForecastPipeline:
    """Build, backtest, gate, reconcile and publish every forecast series."""

    def __init__(
        self,
        builder: SeriesBuilder,
        backtester: Backtester,
        publisher: Publisher,
    ) -> None:
        self.builder = builder
        self.backtester = backtester
        self.publisher = publisher

    async def run_full(self, spec: SeriesSpec, model: SemanticModel) -> ForecastRun:
        """Every stage's output, for scenarios to recompute from without querying again."""
        built = await self.builder.build_one(spec, model)
        selected = self.backtester.run(built)
        return ForecastRun(
            spec=spec,
            built=built,
            selected=selected,
            published=self.publisher.publish(selected, spec),
        )

    async def run_one(self, spec: SeriesSpec, model: SemanticModel) -> PublishedForecast:
        return (await self.run_full(spec, model)).published

    async def run(self, model: SemanticModel) -> list[PublishedForecast]:
        return [await self.run_one(spec, model) for spec in self.builder.specs]
