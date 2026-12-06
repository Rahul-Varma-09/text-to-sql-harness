"""Scenario runner (P8.6): adjustments change the published forecast by known deltas, totals
still add up, and recomputed scenarios re-run the gate and reconciliation."""

import random
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import ValidationError

from app.container import build_container
from harness.config import Settings
from harness.core import FakeClock, Granularity
from harness.forecast import (
    Adjustment,
    Backtester,
    Ets,
    ForecastRun,
    ModelSet,
    Publisher,
    Reconciler,
    Scenario,
    ScenarioError,
    ScenarioRunner,
    SeasonalNaive,
    SeriesNode,
    SeriesSet,
    SeriesSpec,
    gap,
)
from harness.observability import Telemetry, Tracer

S, C = "customers.state", "customers.city"
KA, TS = ((S, "KA"),), ((S, "TS"),)
BLR, MYS, HYD = (*KA, (C, "Bengaluru")), (*KA, (C, "Mysuru")), (*TS, (C, "Hyderabad"))
N = 40
START = date(2026, 1, 5)  # a Monday
SPEC = SeriesSpec(
    id="weekly-revenue",
    title="Weekly revenue",
    domain="sales",
    metric="orders.revenue",
    time="orders.order_date",
    granularity=Granularity.WEEK,
    lookback=N,
    hierarchy=(S, C),
    min_history=8,
)


def history(spike: float = 0.0) -> dict[tuple[Any, ...], list[float]]:
    rng = random.Random(4)  # noqa: S311 - test data
    blr = [100 + 2 * t + rng.gauss(0, 4) for t in range(N)]
    mys = [50 + rng.gauss(0, 3) for _ in range(N)]
    hyd = [80 + rng.gauss(0, 3) for _ in range(N)]
    hyd[-1] += spike
    ka = [a + b for a, b in zip(blr, mys, strict=True)]
    return {
        (): [k + h for k, h in zip(ka, hyd, strict=True)],
        KA: ka,
        TS: hyd,
        BLR: blr,
        MYS: mys,
        HYD: hyd,
    }


def base_run(spike: float = 0.0) -> tuple[ForecastRun, ScenarioRunner]:
    values = history(spike)
    built = SeriesSet(
        spec_id=SPEC.id,
        title=SPEC.title,
        domain="sales",
        metric=SPEC.metric,
        granularity=Granularity.WEEK,
        season=1,
        version="weekly-revenue@v1",
        status="ok",
        periods=tuple(START + timedelta(weeks=i) for i in range(N)),
        levels=(S, C),
        nodes=tuple(
            SeriesNode(key=k, level=len(k), values=tuple(v), first=0, last=N - 1, short=False)
            for k, v in values.items()
        ),
    )
    backtester = Backtester(
        ModelSet((SeasonalNaive(), Ets()), levels=(80, 95), simulations=40, seed=3),
        folds=3,
        min_train=16,
        horizon_days=28,
    )
    publisher = Publisher(
        Reconciler("wls_var"),
        FakeClock(datetime(2026, 12, 7, tzinfo=UTC)),
        margin=0.05,
        levels=(80, 95),
    )
    selected = backtester.run(built)
    run = ForecastRun(
        spec=SPEC, built=built, selected=selected, published=publisher.publish(selected, SPEC)
    )
    return run, ScenarioRunner(backtester, publisher, max_adjustments=5)


RUN, RUNNER = base_run()


def scenario(*adjustments: dict[str, Any]) -> Scenario:
    return Scenario(name="what if", adjustments=tuple(Adjustment(**a) for a in adjustments))


def base_point(key: tuple[Any, ...]) -> tuple[float, ...]:
    node = RUN.published.node(key)
    assert node is not None
    return node.point


def coherent(result: Any) -> float:
    return gap({n.key: n.point for n in result.published.nodes})


# ------------------------------------------------------------------ applied adjustments


def test_scaling_a_city_moves_it_and_everything_above_it_by_the_same_amount() -> None:
    out = RUNNER.run(
        RUN, scenario({"kind": "scale", "value": 0.1, "segment": {S: "KA", C: "Bengaluru"}})
    )
    blr = out.delta(BLR)
    assert blr is not None
    assert blr.delta == pytest.approx([0.1 * p for p in base_point(BLR)])
    assert blr.change == pytest.approx(0.1)
    for above in (KA, ()):
        d = out.delta(above)
        assert d is not None
        assert d.delta == pytest.approx(blr.delta)
    for untouched in (MYS, TS, HYD):
        d = out.delta(untouched)
        assert d is not None
        assert d.total_delta == 0
    assert [d.key for d in out.moved] == [(), KA, BLR]
    assert coherent(out) < 1e-9


def test_shifting_a_state_splits_the_change_among_its_cities_by_share() -> None:
    out = RUNNER.run(RUN, scenario({"kind": "shift", "value": 30, "segment": {S: "KA"}}))
    ka, blr, mys = out.delta(KA), out.delta(BLR), out.delta(MYS)
    assert ka is not None
    assert blr is not None
    assert mys is not None
    assert ka.delta == pytest.approx([30.0] * 4)
    share = [b / k for b, k in zip(base_point(BLR), base_point(KA), strict=True)]
    assert blr.delta == pytest.approx([30 * s for s in share])
    assert [b + m for b, m in zip(blr.delta, mys.delta, strict=True)] == pytest.approx([30.0] * 4)
    assert coherent(out) < 1e-9


def test_a_trend_compounds_from_its_start() -> None:
    periods = RUN.published.periods
    out = RUNNER.run(RUN, scenario({"kind": "trend", "value": 0.02, "start": periods[1]}))
    total = out.delta(())
    assert total is not None
    p = base_point(())
    assert total.delta == pytest.approx(
        [0.0, p[1] * 0.02, p[2] * (1.02**2 - 1), p[3] * (1.02**3 - 1)]
    )
    assert coherent(out) < 1e-9


def test_a_window_limits_the_change_and_adjustments_stack() -> None:
    periods = RUN.published.periods
    out = RUNNER.run(
        RUN,
        scenario(
            {
                "kind": "shift",
                "value": 10,
                "segment": {S: "TS"},
                "start": periods[1],
                "end": periods[2],
            },
            {"kind": "shift", "value": 5, "segment": {S: "TS"}},
        ),
    )
    ts = out.delta(TS)
    assert ts is not None
    assert ts.delta == pytest.approx([5.0, 15.0, 15.0, 5.0])
    assert coherent(out) < 1e-9


def test_intervals_move_with_the_point() -> None:
    out = RUNNER.run(RUN, scenario({"kind": "shift", "value": 25, "segment": {S: "TS"}}))
    before, after = RUN.published.node(TS), out.published.node(TS)
    assert before is not None
    assert after is not None
    assert [
        a - b for a, b in zip(after.intervals[0].lower, before.intervals[0].lower, strict=True)
    ] == pytest.approx([25.0] * 4)


# ------------------------------------------------------------------ recomputed adjustments


def test_leaving_out_an_outlier_refits_the_series_and_reconciles_again() -> None:
    spiked, runner = base_run(spike=300)
    last = spiked.built.periods[-1]
    out = runner.run(
        spiked,
        scenario(
            {"kind": "exclude_history", "segment": {S: "TS", C: "Hyderabad"}, "start": last},
        ),
    )
    hyd = out.delta(HYD)
    assert hyd is not None
    assert hyd.total_delta < 0  # without the spike, Hyderabad is forecast lower
    assert coherent(out) < 1e-9
    assert any("1 periods of history left out for" in n for n in out.notes)


def test_forcing_a_model_publishes_it_past_the_gate() -> None:
    out = RUNNER.run(
        RUN, scenario({"kind": "model", "model": "ets", "segment": {S: "KA", C: "Mysuru"}})
    )
    mysuru = out.published.node(MYS)
    assert mysuru is not None
    assert (mysuru.model, mysuru.fallback, mysuru.reason) == ("ets", False, "forced by a scenario")
    d = out.delta(MYS)
    assert d is not None
    assert d.base_model == (RUN.published.node(MYS).model)  # type: ignore[union-attr]
    assert coherent(out) < 1e-9


def test_the_base_run_is_left_as_it_was() -> None:
    before = RUN.published.model_copy(deep=True)
    RUNNER.run(RUN, scenario({"kind": "scale", "value": 0.5}))
    assert RUN.published == before


# ------------------------------------------------------------------ refusals


@pytest.mark.parametrize(
    ("adjustment", "message"),
    [
        (
            {"kind": "scale", "value": 0.1, "segment": {"customers.segment": "gold"}},
            "not a level of this forecast's hierarchy: customers.segment",
        ),
        (
            {"kind": "scale", "value": 0.1, "segment": {C: "Bengaluru"}},
            "names the hierarchy from the top",
        ),
        ({"kind": "scale", "value": 0.1, "segment": {S: "GA"}}, "no forecast series for state GA"),
        (
            {"kind": "shift", "value": 1, "start": date(2030, 1, 7)},
            "2030-01-07 doesn't start a forecast period",
        ),
        (
            {"kind": "exclude_history", "start": date(2026, 1, 6)},
            "2026-01-06 doesn't start a history period",
        ),
        ({"kind": "model", "model": "prophet"}, "no forecast model 'prophet'"),
    ],
)
def test_a_scenario_that_doesnt_fit_is_refused(adjustment: dict[str, Any], message: str) -> None:
    with pytest.raises(ScenarioError, match=message):
        RUNNER.run(RUN, scenario(adjustment))


def test_too_many_adjustments_are_refused() -> None:
    with pytest.raises(ScenarioError, match="at most 5 adjustments"):
        RUNNER.run(RUN, scenario(*[{"kind": "shift", "value": 1}] * 6))


@pytest.mark.parametrize(
    ("adjustment", "message"),
    [
        ({"kind": "scale"}, "scale needs a value"),
        ({"kind": "scale", "value": -1}, "value > -1"),
        ({"kind": "model"}, "model needs the model's name"),
        ({"kind": "exclude_history"}, "exclude_history needs a start"),
        (
            {"kind": "shift", "value": 1, "start": date(2026, 2, 2), "end": date(2026, 1, 5)},
            "end is before start",
        ),
    ],
)
def test_malformed_adjustments_are_refused(adjustment: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        Adjustment(**adjustment)


# ------------------------------------------------------------------ wiring


def test_scenarios_are_traced(spans: InMemorySpanExporter, telemetry: Telemetry) -> None:
    runner = ScenarioRunner(
        RUNNER.backtester,
        RUNNER.publisher,
        max_adjustments=5,
        tracer=Tracer("forecast", telemetry.provider),
    )
    runner.run(RUN, scenario({"kind": "shift", "value": 1, "segment": {S: "TS"}}))
    span = next(s for s in spans.get_finished_spans() if s.name == "forecast.scenario")
    assert span.attributes is not None
    assert span.attributes["t2s.forecast.moved"] == 3  # Telangana, Hyderabad, the total


def test_the_container_builds_the_runner(settings: Settings, telemetry: Telemetry) -> None:
    assert build_container(settings, telemetry=telemetry).scenarios.max_adjustments == 20
