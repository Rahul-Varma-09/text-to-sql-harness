"""Hierarchical reconciliation (P8.4): after it, children sum to their parents, and the
adjustment lands where the forecasts are least trusted."""

import random
from typing import Any, get_args

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.container import build_container
from harness.config import Settings
from harness.core import Granularity
from harness.forecast import (
    FoldScore,
    Forecast,
    Interval,
    ModelScore,
    NodeForecast,
    Reconciler,
    Selection,
    SetForecast,
    gap,
    reconcile_step,
)
from harness.forecast.reconcile import Method
from harness.observability import Telemetry, Tracer

S, C = "customers.state", "customers.city"
METHODS: tuple[Method, ...] = get_args(Method)


def forecast(point: list[float], width: float = 0.0) -> Forecast:
    intervals = (
        (
            Interval(
                level=80,
                lower=tuple(p - width for p in point),
                upper=tuple(p + width for p in point),
            ),
        )
        if width
        else ()
    )
    return Forecast(
        family="ets",
        label="ETS(A,N,N)",
        season=1,
        point=tuple(point),
        intervals=intervals,
        residual_sd=1.0,
    )


def node(
    key: tuple[Any, ...], point: list[float], rmse: float = 1.0, width: float = 0.0
) -> NodeForecast:
    f = forecast(point, width)
    fold = FoldScore(origin=10, points=len(point), mae=rmse, rmse=rmse, mase=1.0)
    selection = Selection(
        chosen="ets",
        backtested=True,
        folds=1,
        test_horizon=len(point),
        scores=(ModelScore(model="ets", folds=(fold,), mase=1.0, mae=rmse, rmse=rmse),),
        forecast=f,
        baseline=f,
    )
    return NodeForecast(key=key, level=len(key), label=str(key), selection=selection)


def empty(key: tuple[Any, ...]) -> NodeForecast:
    return NodeForecast(key=key, level=len(key), label=str(key), skipped="no data in the window")


def the_set(*nodes: NodeForecast) -> SetForecast:
    h = next(len(n.selection.forecast.point) for n in nodes if n.selection)
    return SetForecast(
        spec_id="weekly-revenue",
        version="v@1",
        status="ok",
        granularity=Granularity.WEEK,
        horizon=h,
        nodes=nodes,
    )


KA, TS = ((S, "KA"),), ((S, "TS"),)


def city(state: tuple[Any, ...], name: str) -> tuple[Any, ...]:
    return (*state, (C, name))


def points(result: Any) -> dict[Any, tuple[float, ...]]:
    return {n.key: n.point for n in result.nodes}


# ------------------------------------------------------------------ the tree maths


def test_one_step_by_hand_with_equal_weights() -> None:
    out = reconcile_step({(): 100.0, KA: 60.0, TS: 30.0}, {(): 1.0, KA: 1.0, TS: 1.0})
    # up: the total's own 100 (variance 1) fused with its children's 90 (variance 2) = 96.67
    assert out[()] == pytest.approx(290 / 3)
    # down: the 6.67 gap split by the children's variances, half each
    assert out[KA] == pytest.approx(60 + 10 / 3)
    assert out[TS] == pytest.approx(30 + 10 / 3)


def test_a_tight_forecast_barely_moves() -> None:
    out = reconcile_step({(): 100.0, KA: 60.0, TS: 30.0}, {(): 1.0, KA: 0.01, TS: 25.0})
    assert out[KA] == pytest.approx(60, abs=0.01)
    assert out[()] == pytest.approx(out[KA] + out[TS])


def test_gap_is_the_largest_relative_miss() -> None:
    assert gap({(): [100.0, 50.0], KA: [60.0, 20.0], TS: [40.0, 20.0]}) == pytest.approx(0.2)
    assert gap({(): [100.0], KA: [60.0], TS: [40.0]}) == 0


# ------------------------------------------------------------------ the reconciler


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_children_sum_to_parents_whatever_the_method(method: Method, seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - test data
    nodes = [node((), [rng.uniform(900, 1100) for _ in range(6)], rmse=rng.uniform(5, 50))]
    for state in (KA, TS):
        nodes.append(
            node(state, [rng.uniform(400, 600) for _ in range(6)], rmse=rng.uniform(5, 50))
        )
        for name in ("a", "b", "c"):
            nodes.append(
                node(
                    city(state, name),
                    [rng.uniform(100, 250) for _ in range(6)],
                    rmse=rng.uniform(1, 40),
                )
            )
    out = Reconciler(method).reconcile(the_set(*nodes))
    assert out.incoherence_before > 0.01
    assert out.incoherence_after < 1e-9
    assert gap(points(out)) < 1e-9


def test_bottom_up_keeps_the_bottom_and_sums_the_rest() -> None:
    out = Reconciler("bottom_up").reconcile(
        the_set(
            node((), [999.0]),
            node(KA, [1.0]),
            node(city(KA, "a"), [10.0]),
            node(city(KA, "b"), [20.0]),
            node(TS, [1.0]),
            node(city(TS, "c"), [5.0]),
        )
    )
    p = points(out)
    assert p[city(KA, "a")] == (10.0,)
    assert p[KA] == pytest.approx((30.0,))
    assert p[TS] == pytest.approx((5.0,))
    assert p[()] == pytest.approx((35.0,))


def test_wls_moves_the_noisiest_forecast_most() -> None:
    out = Reconciler("wls_var").reconcile(
        the_set(
            node((), [100.0], rmse=1),
            node(KA, [60.0], rmse=1),
            node(TS, [30.0], rmse=20),
        )
    )
    ka, ts = out.node(KA), out.node(TS)
    assert ka is not None
    assert ts is not None
    assert ka.adjustment < 0.01
    assert ts.point[0] == pytest.approx(40, abs=0.1)  # the noisy state takes the whole gap
    assert ts.weight == pytest.approx(400)


def test_structural_weights_count_the_bottom_series() -> None:
    out = Reconciler("structural").reconcile(
        the_set(
            node((), [10.0]),
            node(KA, [5.0]),
            node(city(KA, "a"), [2.0]),
            node(city(KA, "b"), [2.0]),
            node(TS, [5.0]),
            node(city(TS, "c"), [5.0]),
        )
    )
    weights = {n.key: n.weight for n in out.nodes}
    assert (weights[()], weights[KA], weights[TS], weights[city(KA, "a")]) == (3, 2, 1, 1)


def test_coherent_forecasts_are_left_alone() -> None:
    out = Reconciler("wls_var").reconcile(
        the_set(
            node((), [90.0, 80.0]),
            node(KA, [60.0, 50.0]),
            node(TS, [30.0, 30.0]),
        )
    )
    assert all(n.adjustment == pytest.approx(0, abs=1e-12) for n in out.nodes)
    assert out.incoherence_before == 0


def test_a_series_that_cant_go_negative_is_held_at_zero() -> None:
    # the total is sure it's 10, the big state is fairly sure of 50, the small one unsure of 1:
    # closing a gap of 41 would push the small state to -40
    out = Reconciler("wls_var").reconcile(
        the_set(
            node((), [10.0], rmse=0.1),
            node(KA, [50.0], rmse=1),
            node(TS, [1.0], rmse=100),
        )
    )
    ts, ka = out.node(TS), out.node(KA)
    assert ts is not None
    assert ka is not None
    assert ts.point == (0.0,)
    assert ts.fixed_at_zero == (0,)
    assert ka.point[0] == pytest.approx(out.node(()).point[0])  # type: ignore[union-attr]
    assert gap(points(out)) < 1e-9
    assert "1 nodes held at 0" in out.notes[0]


def test_a_node_without_data_stays_zero() -> None:
    out = Reconciler("ols").reconcile(
        the_set(
            node((), [100.0]),
            node(KA, [70.0]),
            empty(TS),
        )
    )
    ts = out.node(TS)
    assert ts is not None
    assert (ts.point, ts.model) == ((0.0,), "none")
    assert out.node(KA).point[0] == pytest.approx(out.node(()).point[0])  # type: ignore[union-attr]


def test_intervals_move_with_the_point_and_keep_their_width() -> None:
    out = Reconciler("ols").reconcile(
        the_set(
            node((), [100.0], width=10),
            node(KA, [60.0], width=8),
            node(TS, [30.0], width=5),
        )
    )
    ka = out.node(KA)
    assert ka is not None
    band = ka.intervals[0]
    assert band.upper[0] - band.lower[0] == pytest.approx(16)
    assert (band.lower[0] + band.upper[0]) / 2 == pytest.approx(ka.point[0])


def test_an_empty_set_has_nothing_to_reconcile() -> None:
    out = Reconciler("wls_var").reconcile(
        SetForecast(
            spec_id="x",
            version="v",
            status="skipped",
            granularity=Granularity.WEEK,
            horizon=13,
        )
    )
    assert out.nodes == ()
    assert out.notes == ("nothing to reconcile",)


def test_reconciling_is_traced(spans: InMemorySpanExporter, telemetry: Telemetry) -> None:
    Reconciler("ols", tracer=Tracer("forecast", telemetry.provider)).reconcile(
        the_set(node((), [100.0]), node(KA, [60.0]), node(TS, [30.0]))
    )
    span = next(s for s in spans.get_finished_spans() if s.name == "forecast.reconcile")
    assert span.attributes is not None
    assert span.attributes["t2s.forecast.method"] == "ols"


def test_the_container_reconciles_by_settings(settings: Settings, telemetry: Telemetry) -> None:
    assert build_container(settings, telemetry=telemetry).reconciler.method == "wls_var"
