"""Rolling-origin backtests and model selection (P8.3).

**Folds.** A backtest pretends it is an earlier date: fit on the history up to an origin,
forecast the next ``horizon`` periods, compare with what happened. ``FORECAST_BACKTEST_FOLDS``
origins, the latest ending exactly at the last period, each earlier one a whole horizon
before the next, so their test windows don't overlap. On a short history the origins move
closer together (down to one period apart) and, if that isn't enough, there are fewer folds;
every fold trains on at least ``FORECAST_BACKTEST_MIN_TRAIN`` periods, and a history too
short for even one full horizon is tested on a shorter one. Gaps in the actuals aren't
scored.

**Errors** per fold: MAE, RMSE, and **MASE**: the MAE divided by the training history's own
one-step seasonal-naive error (its average change from one season to the next), so 1.0 means
"as good as copying last season, one step ahead", and series of very different sizes compare
fairly. **Coverage**: the share of actuals inside each prediction interval.

**Selection.** A model must complete every fold to be ranked (a model that can't fit the
earliest, shortest training window is left out, with the reason). The lowest mean MASE wins;
a tie goes to the model listed first in ``FORECAST_MODELS``. The winner and the baseline
(``seasonal_naive``) are then fitted on the whole history for the forecast that is kept: the
baseline's is what the publish gate (P8.5) falls back to.

**Short series** (P8.1's ``short``) and histories too short for a single fold aren't
backtested: they get the baseline, noted.
"""

import math
import statistics
from collections.abc import Sequence
from datetime import date
from typing import Any

from pydantic import Field, NonNegativeInt

from harness.core import CoreModel, Granularity
from harness.forecast.models import (
    Forecast,
    ForecastModel,
    ModelSet,
    NotEnoughHistoryError,
    effective_season,
    prepare,
)
from harness.forecast.series import NodeKey, SeriesNode, SeriesSet
from harness.observability import Tracer
from harness.query import next_period

BASELINE = "seasonal_naive"
DAYS_PER = {
    Granularity.DAY: 1.0,
    Granularity.WEEK: 7.0,
    Granularity.MONTH: 365.25 / 12,
    Granularity.QUARTER: 365.25 / 4,
    Granularity.YEAR: 365.25,
}


def horizon_periods(days: int, granularity: Granularity) -> int:
    """Whole periods that cover ``days`` (at least one): 90 days is 13 weeks, 3 months."""
    return max(1, math.ceil(days / DAYS_PER[granularity] - 1e-9))


def origins(n: int, horizon: int, folds: int, min_train: int) -> tuple[list[int], int]:
    """(fold origins, the horizon they test) for a history of ``n`` periods."""
    if folds < 1 or n - min_train < 1:
        return [], 0
    h = min(horizon, n - min_train)
    room = n - min_train - h
    k = min(folds, room + 1)
    step = min(h, room // (k - 1)) if k > 1 else 0
    latest = n - h
    return [latest - step * (k - 1 - i) for i in range(k)], h


def mase_scale(train: Sequence[float], season: int) -> float:
    """The training history's mean one-step seasonal-naive error (never 0)."""
    m = effective_season(len(train), season)
    diffs = [abs(train[t] - train[t - m]) for t in range(m, len(train))]
    scale = statistics.fmean(diffs) if diffs else 0.0
    if scale > 0:
        return scale
    typical = statistics.fmean(abs(v) for v in train) if train else 0.0
    return typical or 1.0


# ------------------------------------------------------------------ results


class FoldScore(CoreModel):
    origin: NonNegativeInt
    """Index of the first tested period."""
    points: NonNegativeInt
    """Actuals scored (gaps aren't)."""
    mae: float
    rmse: float
    mase: float
    coverage: dict[int, float] = Field(default_factory=dict)
    """Interval level -> share of actuals inside."""


class ModelScore(CoreModel):
    model: str
    folds: tuple[FoldScore, ...] = ()
    mase: float | None = None
    mae: float | None = None
    rmse: float | None = None
    coverage: dict[int, float] = Field(default_factory=dict)
    skipped: str = ""
    """Why it isn't ranked (a fold it couldn't fit)."""


class Selection(CoreModel):
    chosen: str
    backtested: bool
    folds: NonNegativeInt = 0
    test_horizon: NonNegativeInt = 0
    """Periods each fold tested (shorter than the forecast horizon on a short history)."""
    scores: tuple[ModelScore, ...] = ()
    """Ranked models first (best first), then the ones left out."""
    forecast: Forecast
    """The chosen model fitted on the whole history."""
    baseline: Forecast
    """Seasonal-naive on the whole history: what the publish gate falls back to."""
    notes: tuple[str, ...] = ()

    def score(self, model: str) -> ModelScore | None:
        return next((s for s in self.scores if s.model == model), None)


class NodeForecast(CoreModel):
    key: NodeKey
    level: NonNegativeInt
    label: str
    selection: Selection | None = None
    skipped: str = ""


class SetForecast(CoreModel):
    spec_id: str
    version: str
    status: str
    granularity: Granularity
    horizon: NonNegativeInt
    periods: tuple[date, ...] = ()
    """The start of every forecast period."""
    nodes: tuple[NodeForecast, ...] = ()
    notes: tuple[str, ...] = ()

    def node(self, key: NodeKey) -> NodeForecast | None:
        return next((n for n in self.nodes if n.key == key), None)


# ------------------------------------------------------------------ the backtester


def _errors(
    actual: Sequence[float | None], forecast: Forecast, scale: float, origin: int
) -> FoldScore | None:
    pairs = [(a, p) for a, p in zip(actual, forecast.point, strict=False) if a is not None]
    if not pairs:
        return None
    errors = [a - p for a, p in pairs]
    mae = statistics.fmean(abs(e) for e in errors)
    coverage = {}
    for interval in forecast.intervals:
        inside = [
            lo <= a <= hi
            for a, lo, hi in zip(actual, interval.lower, interval.upper, strict=False)
            if a is not None
        ]
        coverage[interval.level] = sum(inside) / len(inside)
    return FoldScore(
        origin=origin,
        points=len(pairs),
        mae=mae,
        rmse=math.sqrt(statistics.fmean(e * e for e in errors)),
        mase=mae / scale,
        coverage=coverage,
    )


def _mean_coverage(folds: Sequence[FoldScore]) -> dict[int, float]:
    weights = sum(f.points for f in folds)
    levels = sorted({lvl for f in folds for lvl in f.coverage})
    return {lvl: sum(f.coverage.get(lvl, 0) * f.points for f in folds) / weights for lvl in levels}


class Backtester:
    def __init__(
        self,
        models: ModelSet,
        *,
        folds: int,
        min_train: int,
        horizon_days: int,
        tracer: Tracer | None = None,
    ) -> None:
        names = [m.name for m in models.models]
        if BASELINE not in names:
            raise ValueError(f"the model set must include the baseline, {BASELINE}")
        self.models = models
        self.folds = folds
        self.min_train = min_train
        self.horizon_days = horizon_days
        self._tracer = tracer or Tracer("forecast")

    def _forecast(
        self,
        model: ForecastModel,
        values: Sequence[float],
        season: int,
        horizon: int,
        nonnegative: bool,
    ) -> Forecast:
        fitted = model.fit(values, season=season)
        return fitted.forecast(
            horizon,
            levels=self.models.levels,
            simulations=self.models.simulations,
            seed=self.models.seed,
            nonnegative=nonnegative,
        )

    def forecast_with(
        self, name: str, history: Sequence[float | None], *, season: int, horizon: int
    ) -> Forecast:
        """One named model fitted on the whole of ``history`` (gaps filled), no backtest."""
        model = next((m for m in self.models.models if m.name == name), None)
        if model is None:
            raise ValueError(f"no forecast model {name!r} in the set")
        values, _ = prepare(history)
        return self._forecast(model, values, season, horizon, min(values) >= 0)

    def select(
        self, history: Sequence[float | None], *, season: int, horizon: int, short: bool = False
    ) -> Selection:
        """Backtest every model on ``history`` and pick one; forecast ``horizon`` periods."""
        values, filled = prepare(history)
        nonnegative = min(values) >= 0
        by_name = {m.name: m for m in self.models.models}
        notes = [f"{filled} missing periods filled by interpolation"] if filled else []
        baseline = self._forecast(by_name[BASELINE], values, season, horizon, nonnegative)
        starts, h = origins(len(values), horizon, self.folds, self.min_train)
        if short or not starts:
            why = "a short series" if short else "too little history to backtest"
            return Selection(
                chosen=BASELINE,
                backtested=False,
                forecast=baseline,
                baseline=baseline,
                notes=(*notes, f"{why}: the baseline is used"),
            )
        scores: list[ModelScore] = []
        for model in self.models.models:
            folds: list[FoldScore] = []
            skipped = ""
            for origin in starts:
                train = values[:origin]
                try:
                    f = self._forecast(model, train, season, h, nonnegative)
                except NotEnoughHistoryError as exc:
                    skipped = f"can't fit {origin} periods: {exc}"
                    break
                fold = _errors(history[origin : origin + h], f, mase_scale(train, season), origin)
                if fold is not None:
                    folds.append(fold)
            if skipped or not folds:
                scores.append(ModelScore(model=model.name, skipped=skipped or "nothing to score"))
                continue
            scores.append(
                ModelScore(
                    model=model.name,
                    folds=tuple(folds),
                    mase=statistics.fmean(f.mase for f in folds),
                    mae=statistics.fmean(f.mae for f in folds),
                    rmse=statistics.fmean(f.rmse for f in folds),
                    coverage=_mean_coverage(folds),
                )
            )
        order = {m.name: i for i, m in enumerate(self.models.models)}
        ranked = sorted(
            (s for s in scores if s.mase is not None),
            key=lambda s: (round(s.mase or 0.0, 9), order[s.model]),
        )
        left_out = [s for s in scores if s.mase is None]
        chosen, forecast = BASELINE, baseline
        for s in ranked:
            if s.model == BASELINE:
                break
            try:
                forecast = self._forecast(by_name[s.model], values, season, horizon, nonnegative)
            except NotEnoughHistoryError as exc:
                notes.append(f"{s.model} won the backtest but can't fit the whole history: {exc}")
                continue
            chosen = s.model
            break
        if len(starts) < self.folds:
            notes.append(f"{len(starts)} of {self.folds} folds fit in the history")
        if h < horizon:
            notes.append(f"folds test {h} periods, not {horizon}: the history is short")
        return Selection(
            chosen=chosen,
            backtested=True,
            folds=len(starts),
            test_horizon=h,
            scores=(*ranked, *left_out),
            forecast=forecast,
            baseline=baseline,
            notes=tuple(notes),
        )

    def run(self, built: SeriesSet) -> SetForecast:
        """Select and forecast every node of a built series set."""
        with self._tracer.stage(
            "backtest", attributes={"t2s.forecast.series_id": built.spec_id}
        ) as span:
            result = self._run(built)
            span.set_attribute("t2s.forecast.nodes", len(result.nodes))
            span.set_attribute(
                "t2s.forecast.backtested",
                sum(1 for n in result.nodes if n.selection and n.selection.backtested),
            )
            return result

    def _run(self, built: SeriesSet) -> SetForecast:
        horizon = horizon_periods(self.horizon_days, built.granularity)
        head: dict[str, Any] = {
            "spec_id": built.spec_id,
            "version": built.version,
            "granularity": built.granularity,
            "horizon": horizon,
        }
        if built.status in {"skipped", "failed", "empty"} or not built.periods:
            return SetForecast(**head, status=built.status, notes=built.notes)
        periods, at = [], built.periods[-1]
        for _ in range(horizon):
            at = next_period(at, built.granularity)
            periods.append(at)
        nodes = [self._node(n, built.season, horizon) for n in built.nodes]
        return SetForecast(
            **head,
            status=built.status,
            periods=tuple(periods),
            nodes=tuple(nodes),
            notes=built.notes,
        )

    def _node(self, node: SeriesNode, season: int, horizon: int) -> NodeForecast:
        head: dict[str, Any] = {"key": node.key, "level": node.level, "label": node.label}
        if node.first is None:
            return NodeForecast(**head, skipped="no data in the window")
        try:
            selection = self.select(node.history, season=season, horizon=horizon, short=node.short)
        except NotEnoughHistoryError as exc:
            return NodeForecast(**head, skipped=str(exc))
        return NodeForecast(**head, selection=selection)
