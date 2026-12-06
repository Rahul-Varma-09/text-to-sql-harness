"""Publish gate and intervals (P8.5): a model publishes only when it beats the baseline by
the margin, otherwise the baseline does, flagged; intervals widen to backtest error."""

from datetime import UTC, datetime
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.container import build_container
from harness.config import Settings
from harness.core import FakeClock, Granularity
from harness.forecast import (
    BASELINE,
    FoldScore,
    Forecast,
    Interval,
    ModelScore,
    NodeForecast,
    Publisher,
    Reconciler,
    Selection,
    SeriesSpec,
    SetForecast,
    backtest_rmse,
    decide,
    gap,
    widen,
)
from harness.observability import Telemetry, Tracer

NOW = datetime(2026, 12, 7, 4, 0, tzinfo=UTC)
KA, TS = (("customers.state", "KA"),), (("customers.state", "TS"),)
SPEC = SeriesSpec(
    id="weekly-revenue",
    title="Weekly revenue",
    domain="sales",
    metric="orders.revenue",
    time="orders.order_date",
    granularity=Granularity.WEEK,
    lookback=104,
    hierarchy=("customers.state",),
)


def forecast(family: str, point: list[float], half: float = 10.0, sd: float = 5.0) -> Forecast:
    return Forecast(
        family=family,
        label=family.upper(),
        season=1,
        point=tuple(point),
        residual_sd=sd,
        intervals=(
            Interval(
                level=80, lower=tuple(p - half for p in point), upper=tuple(p + half for p in point)
            ),
            Interval(
                level=95,
                lower=tuple(p - 2 * half for p in point),
                upper=tuple(p + 2 * half for p in point),
            ),
        ),
    )


def score(model: str, mase: float, rmse: float = 10.0) -> ModelScore:
    fold = FoldScore(origin=20, points=4, mae=rmse, rmse=rmse, mase=mase, coverage={80: 0.6})
    return ModelScore(
        model=model, folds=(fold, fold), mase=mase, mae=rmse, rmse=rmse, coverage={80: 0.6}
    )


def selection(
    chosen: str = "ets",
    mase: float = 0.7,
    base_mase: float = 1.0,
    *,
    point: list[float] | None = None,
    base_point: list[float] | None = None,
    backtested: bool = True,
    rmse: float = 10.0,
    notes: tuple[str, ...] = (),
) -> Selection:
    point = point or [100.0, 100.0]
    base_point = base_point or [90.0, 90.0]
    scores = (
        (score(chosen, mase, rmse), score(BASELINE, base_mase, rmse))
        if chosen != BASELINE
        else (score(BASELINE, base_mase, rmse),)
    )
    return Selection(
        chosen=chosen,
        backtested=backtested,
        folds=2 if backtested else 0,
        test_horizon=2 if backtested else 0,
        scores=scores if backtested else (),
        forecast=forecast(chosen, point) if chosen != BASELINE else forecast(BASELINE, base_point),
        baseline=forecast(BASELINE, base_point),
        notes=notes,
    )


# ------------------------------------------------------------------ the gate


def test_a_model_that_clearly_beats_the_baseline_publishes() -> None:
    d = decide(selection(mase=0.7, base_mase=1.0), margin=0.05)
    assert (d.model, d.fallback, d.mase, d.baseline_mase) == ("ets", False, 0.7, 1.0)


def test_a_lead_within_the_margin_publishes_the_baseline_flagged() -> None:
    d = decide(selection(mase=0.97, base_mase=1.0), margin=0.05)
    assert (d.model, d.fallback) == (BASELINE, True)
    assert d.reason == "ets beat the baseline by less than 5%"
    assert d.mase == 1.0


def test_exactly_the_margin_is_enough() -> None:
    assert decide(selection(mase=0.95, base_mase=1.0), margin=0.05).model == "ets"


def test_when_no_model_beat_it_the_baseline_publishes_flagged() -> None:
    d = decide(selection(chosen=BASELINE, base_mase=1.0), margin=0.05)
    assert (d.model, d.fallback, d.reason) == (
        BASELINE,
        True,
        "no model beat the baseline in backtests",
    )


@pytest.mark.parametrize(
    ("note", "reason"),
    [
        ("a short series: the baseline is used", "a short series"),
        ("too little history to backtest: the baseline is used", "too little history to backtest"),
    ],
)
def test_an_untested_series_publishes_the_baseline_with_why(note: str, reason: str) -> None:
    d = decide(selection(chosen=BASELINE, backtested=False, notes=(note,)), margin=0.05)
    assert (d.model, d.fallback, d.reason) == (BASELINE, True, reason)


# ------------------------------------------------------------------ intervals


def test_intervals_widen_to_the_backtest_error() -> None:
    f = forecast("gbm", [100.0, 200.0], half=10, sd=5)
    wide, factor, source = widen(f, 15.0, (80, 95), nonnegative=False)
    assert (factor, source) == (3.0, "widened")  # RMSE 15 against an in-sample spread of 5
    assert wide.point == f.point
    i80 = wide.interval(80)
    assert i80 is not None
    assert (i80.lower, i80.upper) == ((70.0, 170.0), (130.0, 230.0))


def test_intervals_are_never_narrowed() -> None:
    f = forecast("ets", [100.0], sd=20)
    same, factor, source = widen(f, 10.0, (80,), nonnegative=False)
    assert (same, factor, source) == (f, 1.0, "model")


def test_a_perfect_fit_gets_intervals_from_backtest_error_alone() -> None:
    f = Forecast(family="seasonal_naive", label="naive", season=1, point=(100.0,), residual_sd=0.0)
    built, _, source = widen(f, 10.0, (80, 95), nonnegative=True)
    assert source == "backtest"
    i80, i95 = built.interval(80), built.interval(95)
    assert i80 is not None
    assert i95 is not None
    assert i80.upper[0] - 100 == pytest.approx(12.8155, rel=1e-3)  # z(90%) * RMSE
    assert i95.upper[0] - 100 == pytest.approx(19.5996, rel=1e-3)


def test_widened_bounds_stay_at_or_above_zero_for_a_count() -> None:
    wide, _, _ = widen(forecast("gbm", [3.0], half=2, sd=1), 4.0, (80,), nonnegative=True)
    assert wide.intervals[0].lower == (0.0,)


def test_without_a_backtest_there_is_no_rmse() -> None:
    assert backtest_rmse(selection(backtested=False, chosen=BASELINE), BASELINE) is None
    assert backtest_rmse(selection(rmse=12.0), "ets") == 12.0


# ------------------------------------------------------------------ publishing a set


def node(key: tuple[Any, ...], sel: Selection | None, skipped: str = "") -> NodeForecast:
    return NodeForecast(key=key, level=len(key), label=str(key), selection=sel, skipped=skipped)


def the_set(*nodes: NodeForecast) -> SetForecast:
    return SetForecast(
        spec_id=SPEC.id,
        version="weekly-revenue@v1",
        status="ok",
        granularity=Granularity.WEEK,
        horizon=2,
        periods=(datetime(2026, 12, 7).date(), datetime(2026, 12, 14).date()),
        nodes=nodes,
    )


def publisher(telemetry: Telemetry | None = None) -> Publisher:
    tracer = Tracer("forecast", telemetry.provider) if telemetry else None
    return Publisher(
        Reconciler("wls_var"), FakeClock(NOW), margin=0.05, levels=(95, 80), tracer=tracer
    )


def test_a_set_publishes_gated_reconciled_forecasts(
    spans: InMemorySpanExporter, telemetry: Telemetry
) -> None:
    out = publisher(telemetry).publish(
        the_set(
            node((), selection(mase=0.6, point=[200.0, 200.0], rmse=20)),
            node(KA, selection(mase=0.98, point=[150.0, 150.0], base_point=[120.0, 120.0])),
            node(TS, selection(chosen=BASELINE, base_point=[60.0, 60.0])),
            node((("customers.state", "AP"),), None, skipped="no data in the window"),
        ),
        SPEC,
    )
    assert (out.published_at, out.levels, out.reconcile_method) == (NOW, (80, 95), "wls_var")
    assert (out.title, out.metric) == ("Weekly revenue", "orders.revenue")
    total, ka, ts = out.node(()), out.node(KA), out.node(TS)
    assert total is not None
    assert ka is not None
    assert ts is not None
    assert (total.model, total.fallback, total.widen, total.intervals_from) == (
        "ets",
        False,
        4.0,
        "widened",  # backtest RMSE 20 over an in-sample spread of 5
    )
    assert (ka.model, ka.fallback, ka.reason) == (
        BASELINE,
        True,
        "ets beat the baseline by less than 5%",
    )
    assert (ts.model, ts.fallback) == (BASELINE, True)
    assert [n.model for n in out.flagged] == [BASELINE, BASELINE]
    assert "2 of 3 series publish the baseline, flagged" in out.notes
    assert gap({n.key: n.point for n in out.nodes}) < 1e-9  # gated first, then made to add up
    assert {i.level for i in total.intervals} == {80, 95}
    assert (total.mase, total.baseline_mase, total.rmse, total.folds) == (0.6, 1.0, 20.0, 2)
    assert total.coverage == {80: 0.6}
    empty = out.node((("customers.state", "AP"),))
    assert empty is not None
    assert (empty.model, empty.point) == ("none", (0.0, 0.0))
    span = next(s for s in spans.get_finished_spans() if s.name == "forecast.publish")
    assert span.attributes is not None
    assert span.attributes["t2s.forecast.flagged"] == 2


def test_a_set_with_nothing_built_publishes_nothing() -> None:
    out = publisher().publish(
        SetForecast(
            spec_id=SPEC.id,
            version="v",
            status="skipped",
            granularity=Granularity.WEEK,
            horizon=13,
            notes=("orders.revenue isn't certified",),
        ),
        SPEC,
    )
    assert (out.status, out.nodes) == ("skipped", ())
    assert out.notes == ("orders.revenue isn't certified",)


def test_the_container_wires_the_pipeline(settings: Settings, telemetry: Telemetry) -> None:
    c = build_container(settings, telemetry=telemetry)
    assert (c.publisher.margin, c.publisher.levels) == (0.05, (80, 95))
    assert c.forecaster.publisher is c.publisher
    assert c.forecaster.builder is c.series_builder
