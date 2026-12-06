"""Backtests and model selection (P8.3): fold placement, error maths and the selection rules,
on fixtures with known answers."""

import random
from collections.abc import Sequence
from datetime import date, timedelta
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import ValidationError

from app.container import build_container
from harness.config import Settings
from harness.core import Granularity
from harness.forecast import (
    BASELINE,
    Backtester,
    Ets,
    Fitted,
    ModelSet,
    NotEnoughHistoryError,
    SeasonalNaive,
    SeriesNode,
    SeriesSet,
    horizon_periods,
    mase_scale,
    origins,
)
from harness.observability import Telemetry, Tracer

WEEKLY = (120.0, 80.0, 60.0, 40.0, 90.0, -150.0, -240.0)


def series(
    n: int, *, slope: float = 0, season: Sequence[float] = (), noise: float = 0
) -> list[float]:
    rng = random.Random(2)  # noqa: S311 - synthetic test data
    return [
        1000 + slope * t + (season[t % len(season)] if season else 0) + rng.gauss(0, noise)
        for t in range(n)
    ]


# ------------------------------------------------------------------ fakes with known errors


class _Line(Fitted):
    """Forecasts ``truth(t)`` plus a fixed ``bias``, from the end of its training history."""

    def __init__(self, name: str, n: int, bias: float) -> None:
        self.family, self.label, self.season = name, name, 1
        self.params, self.notes = {}, []
        self.residuals = [-1.0, 1.0]
        self._n, self._bias = n, bias

    def path(self, shocks: Sequence[float]) -> list[float]:
        return [truth(self._n + h) + self._bias + e for h, e in enumerate(shocks)]


class Fake:
    def __init__(self, name: str, bias: float, needs: int = 0) -> None:
        self.name, self.bias, self.needs = name, bias, needs

    def fit(self, history: Sequence[float], *, season: int) -> Fitted:
        if len(history) < self.needs:
            raise NotEnoughHistoryError(f"needs {self.needs} periods")
        return _Line(self.name, len(history), self.bias)


def truth(t: int) -> float:
    return 100.0 + 2 * t  # a straight line: seasonal naive (naive here) lags by 2 a step


def make_backtester(
    *models: Any, folds: int = 4, min_train: int = 12, days: int = 28
) -> Backtester:
    return Backtester(
        ModelSet((SeasonalNaive(), *models), levels=(80,), simulations=20, seed=1),
        folds=folds,
        min_train=min_train,
        horizon_days=days,
    )


LINE = [truth(t) for t in range(60)]


# ------------------------------------------------------------------ folds and errors


@pytest.mark.parametrize(
    ("granularity", "periods"),
    [
        (Granularity.DAY, 90),
        (Granularity.WEEK, 13),
        (Granularity.MONTH, 3),
        (Granularity.QUARTER, 1),
        (Granularity.YEAR, 1),
    ],
)
def test_the_horizon_is_whole_periods_covering_the_days(
    granularity: Granularity, periods: int
) -> None:
    assert horizon_periods(90, granularity) == periods
    assert horizon_periods(7, Granularity.WEEK) == 1


@pytest.mark.parametrize(
    ("n", "expected"),
    [
        (100, ([48, 61, 74, 87], 13)),  # room for four whole horizons, none overlapping
        (40, ([12, 17, 22, 27], 13)),  # tight: origins move closer
        (27, ([12, 13, 14], 13)),  # tighter still: three folds one period apart
        (20, ([12], 8)),  # one fold, on a shorter horizon
        (12, ([], 0)),  # nothing left to test
    ],
)
def test_fold_origins(n: int, expected: tuple[list[int], int]) -> None:
    assert origins(n, 13, 4, 12) == expected


def test_mase_scale_is_the_seasonal_naive_step_error() -> None:
    assert mase_scale([1, 2, 4, 7], 1) == pytest.approx(2)  # |1|, |2|, |3|
    assert mase_scale([5, 5, 5, 5], 1) == 5  # no change at all: the typical size instead
    assert mase_scale([0, 0, 0], 1) == 1


# ------------------------------------------------------------------ selection


def test_the_lowest_mean_mase_wins() -> None:
    sel = make_backtester(Fake("close", bias=1), Fake("exact", bias=0)).select(
        LINE, season=1, horizon=4
    )
    assert sel.backtested
    assert sel.chosen == "exact"
    assert [s.model for s in sel.scores] == ["exact", "close", BASELINE]
    exact, close = sel.score("exact"), sel.score("close")
    assert exact is not None
    assert exact.mase == 0
    assert close is not None
    assert close.mae == pytest.approx(1)
    assert close.mase == pytest.approx(0.5)  # MAE 1 over a naive step error of 2
    assert sel.forecast.family == "exact"
    assert sel.baseline.family == BASELINE


def test_a_tie_goes_to_the_model_listed_first() -> None:
    sel = make_backtester(Fake("first", bias=1), Fake("second", bias=-1)).select(
        LINE, season=1, horizon=4
    )
    assert sel.chosen == "first"


def test_the_baseline_is_kept_when_nothing_beats_it() -> None:
    sel = make_backtester(Fake("poor", bias=50)).select(LINE, season=1, horizon=4)
    assert sel.chosen == BASELINE
    assert sel.forecast == sel.baseline


def test_a_model_that_cant_fit_every_fold_is_left_out_with_the_reason() -> None:
    sel = make_backtester(Fake("hungry", bias=0, needs=50)).select(LINE, season=1, horizon=4)
    hungry = sel.score("hungry")
    assert hungry is not None
    assert hungry.mase is None
    assert hungry.skipped == "can't fit 44 periods: needs 50 periods"
    assert sel.chosen == BASELINE  # the only ranked model
    assert sel.scores[-1].model == "hungry"


def test_folds_and_coverage_are_reported() -> None:
    sel = make_backtester(Fake("exact", bias=0)).select(LINE, season=1, horizon=4)
    assert sel.folds == 4
    assert sel.test_horizon == 4
    exact = sel.score("exact")
    assert exact is not None
    assert [f.origin for f in exact.folds] == [44, 48, 52, 56]
    assert exact.coverage == {80: 1.0}  # every actual inside its ±1 band


def test_gaps_in_the_actuals_are_not_scored() -> None:
    history: list[float | None] = list(LINE)
    history[57] = None
    sel = make_backtester(Fake("exact", bias=0)).select(history, season=1, horizon=4)
    exact = sel.score("exact")
    assert exact is not None
    assert exact.folds[-1].points == 3
    assert "1 missing periods filled by interpolation" in sel.notes


def test_short_series_and_short_histories_get_the_baseline() -> None:
    short = make_backtester(Fake("exact", bias=0)).select(LINE, season=1, horizon=4, short=True)
    assert (short.chosen, short.backtested) == (BASELINE, False)
    assert "a short series: the baseline is used" in short.notes
    tiny = make_backtester(Fake("exact", bias=0)).select(LINE[:12], season=1, horizon=4)
    assert (tiny.chosen, tiny.backtested) == (BASELINE, False)
    assert "too little history to backtest: the baseline is used" in tiny.notes


def test_a_short_history_says_how_its_folds_shrank() -> None:
    sel = make_backtester(Fake("exact", bias=0), days=13 * 7).select(
        LINE[:27], season=1, horizon=13
    )
    assert sel.folds == 3
    assert "3 of 4 folds fit in the history" in sel.notes


def test_real_models_ets_beats_the_baseline_on_trend_and_season() -> None:
    y = series(84, slope=3, season=WEEKLY, noise=10)
    sel = make_backtester(Ets()).select(y, season=7, horizon=14)
    assert sel.chosen == "ets"
    ets, base = sel.score("ets"), sel.score(BASELINE)
    assert ets is not None
    assert base is not None
    assert ets.mase is not None
    assert base.mase is not None
    assert ets.mase < base.mase


def test_real_models_a_repeating_season_keeps_the_baseline() -> None:
    sel = make_backtester(Ets()).select(series(84, season=WEEKLY), season=7, horizon=14)
    assert sel.chosen == BASELINE  # copying last season is already exact


def test_the_set_needs_its_baseline() -> None:
    with pytest.raises(ValueError, match="must include the baseline"):
        Backtester(
            ModelSet([Ets()], levels=(80,), simulations=10, seed=1),
            folds=2,
            min_train=5,
            horizon_days=7,
        )


# ------------------------------------------------------------------ a whole set


def built(nodes: list[SeriesNode], status: str = "ok") -> SeriesSet:
    start = date(2026, 6, 1)
    return SeriesSet(
        spec_id="weekly-revenue",
        title="Weekly revenue",
        domain="sales",
        metric="orders.revenue",
        granularity=Granularity.WEEK,
        season=1,
        version="v@1",
        status=status,  # type: ignore[arg-type]
        periods=tuple(start + timedelta(weeks=i) for i in range(len(nodes[0].values))),
        nodes=tuple(nodes),
    )


def node(key: tuple[Any, ...], values: Sequence[float | None], short: bool = False) -> SeriesNode:
    known = [i for i, v in enumerate(values) if v is not None]
    return SeriesNode(
        key=key,
        level=len(key),
        values=tuple(values),
        first=known[0] if known else None,
        last=known[-1] if known else None,
        short=short,
    )


def test_a_set_forecasts_every_node_over_the_next_periods(
    spans: InMemorySpanExporter, telemetry: Telemetry
) -> None:
    state = (("customers.state", "KA"),)
    nodes = [
        node((), LINE),
        node(state, LINE),
        node((*state, ("customers.city", "Mysuru")), [*[None] * 56, *LINE[:4]], short=True),
        node((*state, ("customers.city", "Udupi")), [None] * 60),
    ]
    b = Backtester(
        ModelSet((SeasonalNaive(), Fake("exact", bias=0)), levels=(80,), simulations=10, seed=1),
        folds=2,
        min_train=12,
        horizon_days=21,
        tracer=Tracer("forecast", telemetry.provider),
    )
    the_set = built(nodes)
    out = b.run(the_set)
    assert out.horizon == 3
    last = the_set.periods[-1]
    assert out.periods == tuple(last + timedelta(weeks=k) for k in (1, 2, 3))
    total = out.node(())
    assert total is not None
    assert total.selection is not None
    assert total.selection.chosen == "exact"
    assert len(total.selection.forecast.point) == 3
    mysuru = out.nodes[2].selection
    assert mysuru is not None
    assert mysuru.chosen == BASELINE
    assert not mysuru.backtested
    assert out.nodes[3].skipped == "no data in the window"
    span = next(s for s in spans.get_finished_spans() if s.name == "forecast.backtest")
    assert span.attributes is not None
    assert span.attributes["t2s.forecast.backtested"] == 2


def test_a_set_that_wasnt_built_forecasts_nothing() -> None:
    out = make_backtester().run(built([node((), LINE)], status="skipped"))
    assert out.status == "skipped"
    assert out.nodes == ()


# ------------------------------------------------------------------ settings


def test_settings_refuse_a_model_set_without_the_baseline(settings: Settings) -> None:
    data = settings.forecast.model_dump(by_alias=True)
    data["FORECAST_MODELS"] = "ets,arima"
    with pytest.raises(ValidationError, match="must include seasonal_naive"):
        type(settings.forecast).model_validate(data)


def test_the_container_builds_the_backtester(settings: Settings, telemetry: Telemetry) -> None:
    b = build_container(settings, telemetry=telemetry).backtester
    assert (b.folds, b.min_train, b.horizon_days) == (4, 16, 90)
