"""Forecast models (P8.2): each model recovers known synthetic patterns; intervals, gaps,
floors and the model set behave."""

import random
from collections.abc import Callable, Sequence

import pytest

from app.container import build_container
from harness.config import Settings
from harness.forecast import (
    Arima,
    Ets,
    Forecast,
    GradientBoosting,
    ModelOptions,
    ModelSet,
    NotEnoughHistoryError,
    SeasonalNaive,
    SeriesNode,
    build_models,
    effective_season,
    least_squares,
    prepare,
)
from harness.observability import Telemetry

WEEKLY = (120.0, 80.0, 60.0, 40.0, 90.0, -150.0, -240.0)  # busy weekdays, quiet weekends
OPTIONS = ModelOptions(arima_max_order=2, gbm_rounds=60, gbm_depth=3, gbm_learning_rate=0.1)
H = 14


def series(
    n: int,
    *,
    level: float = 1000,
    slope: float = 0,
    season: Sequence[float] = (),
    noise: float = 0,
    ar: float = 0,
    walk: bool = False,
    seed: int = 1,
) -> list[float]:
    """level + slope·t + season + noise (AR(1) noise with ``ar``; a random walk with ``walk``)."""
    rng = random.Random(seed)  # noqa: S311 - synthetic test data
    out, e, w = [], 0.0, 0.0
    for t in range(n):
        e = ar * e + rng.gauss(0, noise)
        w += rng.gauss(0, noise) if walk else 0
        out.append(level + slope * t + (season[t % len(season)] if season else 0) + e + w)
    return out


def mape(f: Forecast, truth: Callable[[int], float], start: int) -> float:
    return sum(abs(f.point[h] - truth(start + h)) / abs(truth(start + h)) for h in range(H)) / H


def run(model: object, y: list[float], season: int, **kw: object) -> Forecast:
    fitted = model.fit(y, season=season)  # type: ignore[attr-defined]
    options: dict[str, object] = {
        "levels": (80, 95),
        "simulations": 200,
        "seed": 7,
        "nonnegative": False,
        **kw,
    }
    return fitted.forecast(H, **options)  # type: ignore[no-any-return]


# ------------------------------------------------------------------ helpers


def test_gaps_are_filled_between_neighbours_and_edges_take_the_nearest() -> None:
    values, filled = prepare([None, 10.0, None, None, 40.0, None])
    assert values == [10.0, 10.0, 20.0, 30.0, 40.0, 40.0]
    assert filled == 4
    with pytest.raises(NotEnoughHistoryError):
        prepare([None, 5.0, None])


def test_a_season_needs_two_whole_cycles() -> None:
    assert effective_season(104, 52) == 52
    assert effective_season(103, 52) == 1
    assert effective_season(48, 1) == 1


def test_least_squares_recovers_a_line() -> None:
    a, b = least_squares([[1.0, float(t)] for t in range(10)], [3 + 2 * t for t in range(10)])
    assert [a, b] == pytest.approx([3, 2])


# ------------------------------------------------------------------ seasonal naive


def test_seasonal_naive_repeats_the_last_season() -> None:
    y = series(28, season=WEEKLY)
    f = run(SeasonalNaive(), y, 7)
    assert f.label == "seasonal naive [7]"
    assert f.point == pytest.approx([1000 + WEEKLY[(28 + h) % 7] for h in range(H)])


def test_seasonal_naive_intervals_step_up_once_per_season() -> None:
    f = run(SeasonalNaive(), series(70, season=WEEKLY, noise=15), 7)
    band = f.interval(80)
    assert band is not None
    width = [u - lo for lo, u in zip(band.lower, band.upper, strict=True)]
    first, second = sum(width[:7]) / 7, sum(width[7:]) / 7
    assert second == pytest.approx(first * 2**0.5, rel=0.25)  # two shocks deep, not one


def test_too_little_history_for_the_season_falls_back_to_naive() -> None:
    f = run(SeasonalNaive(), series(60, season=WEEKLY), 52)
    assert f.label == "naive"
    assert f.season == 1
    assert "fewer than two cycles of the season (52)" in f.notes[0]
    assert f.point == pytest.approx([series(60, season=WEEKLY)[-1]] * H)


# ------------------------------------------------------------------ ETS


@pytest.mark.parametrize(
    ("shape", "kw", "season", "label"),
    [
        ("flat", {"noise": 20}, 1, "ETS(A,N,N)"),
        ("trend", {"slope": 5, "noise": 10}, 1, "ETS(A,A,N)"),
        ("season", {"season": WEEKLY, "noise": 10}, 7, "ETS(A,N,A)"),
        ("trend and season", {"slope": 3, "season": WEEKLY, "noise": 10}, 7, "ETS(A,A,A)"),
    ],
)
def test_ets_picks_the_form_the_data_has(
    shape: str, kw: dict[str, object], season: int, label: str
) -> None:
    y = series(112, **kw)  # type: ignore[arg-type]
    f = run(Ets(), y, season)
    assert f.label == label, shape
    slope = float(kw.get("slope", 0))  # type: ignore[arg-type]
    pattern: Sequence[float] = kw.get("season", ())  # type: ignore[assignment]

    def truth(t: int) -> float:
        return 1000 + slope * t + (pattern[t % len(pattern)] if pattern else 0)

    assert mape(f, truth, 112) < 0.01


# ------------------------------------------------------------------ ARIMA


def test_arima_differences_a_wandering_series() -> None:
    f = run(Arima(2), series(150, noise=10, walk=True, slope=2), 1)
    assert f.label.startswith("ARIMA(")
    assert ",1," in f.label  # d = 1


def test_arima_differences_by_season_when_the_season_repeats() -> None:
    y = series(112, slope=3, season=WEEKLY, noise=10)
    f = run(Arima(2), y, 7)
    assert f.label.endswith("(0,1,0)[7]")
    assert mape(f, lambda t: 1000 + 3 * t + WEEKLY[t % 7], 112) < 0.01


def test_arima_on_an_ar1_series_fits_the_noise_and_reverts_to_the_mean() -> None:
    y = series(300, noise=10, ar=0.7, seed=3)
    f = run(Arima(2), y, 1)
    assert f.residual_sd == pytest.approx(10, rel=0.15)  # the shocks, not the AR swings
    assert abs(f.point[-1] - 1000) < abs(y[-1] - 1000) + 1  # heading back to the mean
    assert f.point[-1] == pytest.approx(1000, rel=0.02)


def test_arima_needs_enough_history() -> None:
    with pytest.raises(NotEnoughHistoryError):
        Arima(2).fit(series(10, noise=5), season=1)


# ------------------------------------------------------------------ gradient boosting


def test_gradient_boosting_follows_trend_and_season() -> None:
    y = series(112, slope=3, season=WEEKLY, noise=10)
    f = run(GradientBoosting(60, 3, 0.1), y, 7)
    assert f.family == "gbm"
    assert f.params["slope"] == pytest.approx(3, rel=0.1)
    assert mape(f, lambda t: 1000 + 3 * t + WEEKLY[t % 7], 112) < 0.025


def test_gradient_boosting_needs_history_past_its_lags() -> None:
    with pytest.raises(NotEnoughHistoryError):
        GradientBoosting(10, 2, 0.1).fit(series(18, season=WEEKLY), season=7)


# ------------------------------------------------------------------ intervals


def test_intervals_nest_around_the_point_and_widen_for_a_random_walk() -> None:
    f = run(SeasonalNaive(), series(120, noise=10, walk=True), 1)
    i80, i95 = f.interval(80), f.interval(95)
    assert i80 is not None
    assert i95 is not None
    for h in range(H):
        assert i95.lower[h] <= i80.lower[h] <= f.point[h] <= i80.upper[h] <= i95.upper[h]
    width = [u - lo for lo, u in zip(i80.lower, i80.upper, strict=True)]
    assert width[-1] > 2.5 * width[0]  # about √14 times wider by the end


def test_eighty_percent_of_outcomes_land_in_the_80_percent_interval() -> None:
    y = series(112, noise=20, seed=5)
    f = run(Ets(), y, 1, simulations=400)
    band = f.interval(80)
    assert band is not None
    rng = random.Random(99)  # noqa: S311
    outcomes = [1000 + rng.gauss(0, 20) for _ in range(2000)]
    inside = sum(band.lower[0] <= v <= band.upper[0] for v in outcomes) / len(outcomes)
    assert 0.7 <= inside <= 0.9


def test_the_same_history_gives_the_same_forecast() -> None:
    y = series(112, slope=3, season=WEEKLY, noise=10)
    models = build_models(["seasonal_naive", "ets", "arima", "gbm"], OPTIONS)
    a = ModelSet(models, levels=(80, 95), simulations=100, seed=7).run(y, season=7, horizon=H)
    b = ModelSet(models, levels=(80, 95), simulations=100, seed=7).run(y, season=7, horizon=H)
    assert a == b


def test_no_simulations_means_no_intervals() -> None:
    f = run(Ets(), series(60, noise=5), 1, simulations=0)
    assert f.intervals == ()


# ------------------------------------------------------------------ the set


def test_counts_are_never_forecast_below_zero() -> None:
    y = series(80, level=3, noise=2, seed=4)
    y = [max(0.0, round(v)) for v in y]
    out = ModelSet(
        build_models(["seasonal_naive", "ets"], OPTIONS), levels=(95,), simulations=200, seed=7
    ).run(y, season=1, horizon=H)
    for f in out.forecasts:
        assert min(f.point) >= 0
        assert min(f.intervals[0].lower) >= 0


def test_gaps_are_filled_and_noted() -> None:
    y: list[float | None] = list(series(60, noise=5))
    y[10] = y[30] = None
    out = ModelSet(build_models(["ets"], OPTIONS), levels=(80,), simulations=50, seed=1).run(
        y, season=1, horizon=H
    )
    assert out.filled == 2
    assert "2 missing periods filled by interpolation" in out.forecasts[0].notes


def test_models_that_cant_run_are_skipped_with_the_reason() -> None:
    out = ModelSet(
        build_models(["seasonal_naive", "ets", "arima", "gbm"], OPTIONS),
        levels=(80,),
        simulations=50,
        seed=1,
    ).run(series(11, noise=5), season=1, horizon=H)
    assert [f.family for f in out.forecasts] == ["seasonal_naive", "ets"]
    assert set(out.skipped) == {"arima", "gbm"}
    assert "12 periods" in out.skipped["arima"]


def test_a_series_node_forecasts_from_its_first_data() -> None:
    values = (None, None, *series(60, slope=2, noise=5))
    node = SeriesNode(key=(), level=0, values=values, first=2, last=61, short=False)
    out = ModelSet(build_models(["ets"], OPTIONS), levels=(80,), simulations=50, seed=1).run(
        node.history, season=1, horizon=H
    )
    assert out.filled == 0
    assert out.forecasts[0].point[0] == pytest.approx(1000 + 2 * 60, rel=0.02)


def test_unknown_models_are_refused_and_repeats_dropped() -> None:
    with pytest.raises(ValueError, match="unknown forecast models: prophet"):
        build_models(["ets", "prophet"], OPTIONS)
    assert [m.name for m in build_models(["ets", "arima", "ets"], OPTIONS)] == ["ets", "arima"]


def test_the_container_builds_the_set_from_settings(
    settings: Settings, telemetry: Telemetry
) -> None:
    models = build_container(settings, telemetry=telemetry).forecast_models
    assert [m.name for m in models.models] == ["seasonal_naive", "ets", "arima", "gbm"]
    assert models.levels == (80, 95)
