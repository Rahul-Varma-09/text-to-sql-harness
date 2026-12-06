"""P8.3 nightly: the full backtest on real history. Every shipped forecast series is built from
the test stack's Cube and ClickHouse seed, every node backtested on rolling origins, and a
model chosen. Needs ``make infra-up``.

Nothing in the seed is certified (backlog O2), so the two forecast metrics are certified in
memory for the run; the files and the stack stay as they were."""

import math
from pathlib import Path

import pytest

from app.container import build_container
from harness.config import Settings, load_settings
from harness.core import SemanticModel
from harness.forecast import BASELINE, Adjustment, Scenario, SeriesSet, SetForecast, gap

pytestmark = [pytest.mark.cube, pytest.mark.clickhouse]

REPO_ROOT = Path(__file__).resolve().parents[3]
CERTIFIED = {"orders.revenue", "orders.order_count"}


def _settings() -> Settings:
    base = load_settings(REPO_ROOT / ".env.integration", environ={})
    return base.model_copy(
        update={"stores": base.stores.model_copy(update={"meta_db_adapter": "memory"})}
    )


def _certified(model: SemanticModel) -> SemanticModel:
    entities = tuple(
        e.model_copy(
            update={
                "metrics": tuple(
                    m.model_copy(update={"certified": f"{e.name}.{m.name}" in CERTIFIED})
                    for m in e.metrics
                )
            }
        )
        for e in model.entities
    )
    return model.model_copy(update={"entities": entities})


async def test_every_shipped_series_is_backtested_and_a_model_chosen() -> None:
    settings = _settings()
    container = build_container(settings)
    await container.stores.open()
    try:
        model = _certified(await container.semantic.model())
        runs: dict[str, tuple[SeriesSet, SetForecast]] = {}
        for spec in container.series_builder.specs:
            built = await container.series_builder.build_one(spec, model)
            runs[spec.id] = (built, container.backtester.run(built))
    finally:
        await container.stores.close()

    names = {m.name for m in container.forecast_models.models}
    levels = set(settings.forecast.intervals)
    for spec_id, (built, out) in runs.items():
        assert built.status == "ok", (spec_id, built.notes)
        assert out.status == "ok"
        assert len(out.periods) == out.horizon
        for node in out.nodes:
            if node.selection is None:
                assert node.skipped, (spec_id, node.label)
                continue
            sel = node.selection
            assert sel.chosen in names
            assert len(sel.forecast.point) == out.horizon
            assert len(sel.baseline.point) == out.horizon
            assert sel.baseline.family == BASELINE
            assert min(sel.forecast.point) >= 0  # revenue and orders never go negative
            assert {i.level for i in sel.forecast.intervals} == levels
            for score in sel.scores:
                if score.mase is None:
                    assert score.skipped
                    continue
                assert math.isfinite(score.mase)
                assert len(score.folds) == sel.folds
                assert all(0 <= c <= 1 for c in score.coverage.values())
            if sel.backtested:
                ranked = [s for s in sel.scores if s.mase is not None]
                assert ranked[0].model == sel.chosen or sel.chosen == BASELINE

    # weekly totals have 48 weeks of seed data: four folds of 13 weeks each fit
    for spec_id in ("weekly-revenue", "weekly-orders"):
        total = runs[spec_id][1].node(())
        assert total is not None
        assert total.selection is not None
        assert total.selection.backtested
        assert total.selection.folds == settings.forecast.backtest_folds
        assert total.selection.test_horizon == 13

    # monthly revenue has 11 months: too short to model, so the baseline is used, untested
    monthly = runs["monthly-revenue"][1].node(())
    assert monthly is not None
    assert monthly.selection is not None
    assert (monthly.selection.chosen, monthly.selection.backtested) == (BASELINE, False)


async def test_the_seed_forecasts_reconcile_to_add_up() -> None:
    """P8.4 on real forecasts: weekly revenue and orders by state and city, made to add up."""
    settings = _settings()
    container = build_container(settings)
    await container.stores.open()
    try:
        model = _certified(await container.semantic.model())
        for spec_id in ("weekly-revenue", "weekly-orders"):
            built = await container.series_builder.build_one(
                container.series_builder.spec(spec_id), model
            )
            out = container.reconciler.reconcile(container.backtester.run(built))
            assert out.method == settings.forecast.reconcile_method
            assert out.incoherence_before > 0  # node-by-node forecasts don't add up
            assert out.incoherence_after < 1e-9, spec_id
            assert gap({n.key: n.point for n in out.nodes}) < 1e-9
            assert all(min(n.point) >= 0 for n in out.nodes)
            total = out.node(())
            assert total is not None
            assert len(total.point) == 13
    finally:
        await container.stores.close()


async def test_the_exit_gate_forecasts_publish_with_intervals_and_backtest_error() -> None:
    """Phase 8's exit gate on the seed: every certified series publishes with intervals and
    backtest error; a series that doesn't beat the baseline publishes the baseline, flagged."""
    settings = _settings()
    container = build_container(settings)
    await container.stores.open()
    try:
        published = await container.forecaster.run(_certified(await container.semantic.model()))
    finally:
        await container.stores.close()

    levels = tuple(sorted(settings.forecast.intervals))
    assert {p.spec_id for p in published} == {"weekly-revenue", "weekly-orders", "monthly-revenue"}
    for p in published:
        assert p.status == "ok", (p.spec_id, p.notes)
        assert p.levels == levels
        assert gap({n.key: n.point for n in p.nodes}) < 1e-9
        for n in p.nodes:
            if n.model == "none":
                continue
            assert {i.level for i in n.intervals} == set(levels), (p.spec_id, n.label)
            assert len(n.point) == len(p.periods)
            if n.fallback:
                assert n.model == BASELINE
                assert n.reason
            else:
                assert n.mase is not None
                assert n.baseline_mase is not None
                assert n.mase <= n.baseline_mase * (1 - settings.forecast.publish_margin)
            if n.folds:
                assert n.rmse is not None  # backtest error, in the metric's units
            if n.model == "gbm":
                assert n.widen > 1  # its own intervals were too narrow (backlog G8)

    weekly = next(p for p in published if p.spec_id == "weekly-revenue")
    total = weekly.node(())
    assert total is not None
    assert total.folds == settings.forecast.backtest_folds
    monthly = next(p for p in published if p.spec_id == "monthly-revenue").node(())
    assert monthly is not None
    assert (monthly.model, monthly.fallback, monthly.reason) == (BASELINE, True, "a short series")


async def test_a_scenario_on_the_seed_recomputes_and_still_adds_up() -> None:
    """P8.6 on real forecasts: one state's revenue scaled up, one city's history trimmed."""
    settings = _settings()
    container = build_container(settings)
    await container.stores.open()
    try:
        builder = container.series_builder
        run = await container.forecaster.run_full(
            builder.spec("weekly-revenue"), _certified(await container.semantic.model())
        )
    finally:
        await container.stores.close()
    states = [n for n in run.published.nodes if n.level == 1 and n.model != "none"]
    state = max(states, key=lambda n: sum(n.point))  # the biggest state
    ((dimension, value),) = state.key
    city = max(
        (n for n in run.published.nodes if n.level == 2 and n.key[:1] == state.key),
        key=lambda n: sum(n.point),
    )
    out = container.scenarios.run(
        run,
        Scenario(
            name="growth push",
            adjustments=(
                Adjustment(kind="scale", value=0.1, segment={dimension: value}),
                Adjustment(
                    kind="exclude_history",
                    segment=dict(city.key),
                    start=run.built.periods[-1],
                ),
            ),
        ),
    )
    assert gap({n.key: n.point for n in out.published.nodes}) < 1e-9
    total = out.delta(())
    assert total is not None
    assert total.total_delta != 0
    assert {d.key for d in out.moved} >= {(), state.key}
