"""The forecast service (P8.8): runs stored and read back whole, the catalog, scenarios and
explanations on the stored run, and chat questions matched to a published series."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from harness.core import (
    FakeLlmClient,
    Filter,
    FilterOp,
    Granularity,
    InMemoryForecastStore,
    NotFoundError,
    QueryIR,
    RelativeRange,
    SemanticModel,
    TimeWindow,
)
from harness.forecast import (
    EXPLAINER_SKILL,
    Adjustment,
    ForecastExplainer,
    ForecastService,
    Scenario,
    ScenarioRunner,
    match_series,
)
from harness.forecast.explain import PURPOSE
from harness.semantic import YamlSemanticStore
from harness.skills import load_skill, parse_pins
from testkit.forecast_runs import CITY, STATE, certified, pipeline

REPO = Path(__file__).resolve().parents[3]
MODEL = certified(asyncio.run(YamlSemanticStore(REPO / "semantic" / "model").load()))
PINS = ("forecast-explainer@1.0.0",)


def service(llm: Any = None) -> ForecastService:
    p = pipeline()
    explainer = ForecastExplainer(
        llm or FakeLlmClient({PURPOSE: "not json"}),
        load_skill(REPO / "skills", EXPLAINER_SKILL, parse_pins(PINS)),
        max_tokens=1000,
        repair_max=0,
        grouping="international",
        currency="₹",
    )

    async def model() -> SemanticModel:
        return MODEL

    return ForecastService(
        p,
        InMemoryForecastStore(),
        ScenarioRunner(p.backtester, p.publisher, max_adjustments=5),
        explainer,
        model,
    )


def weekly(*filters: Filter, metric: str = "orders.revenue", **time: Any) -> QueryIR:
    window = {
        "dimension": "orders.order_date",
        "granularity": Granularity.WEEK,
        "period": RelativeRange(unit=Granularity.WEEK, count=12),
        **time,
    }
    return QueryIR(metrics=(metric,), filters=filters, time=TimeWindow(**window))


def eq(member: str, value: str) -> Filter:
    return Filter(member=member, op=FilterOp.EQUALS, values=(value,))


# ------------------------------------------------------------------ matching


SPEC = pipeline().builder.spec("weekly-revenue")


@pytest.mark.parametrize(
    ("ir", "key"),
    [
        (weekly(), ()),
        (weekly(eq(STATE, "KA")), ((STATE, "KA"),)),
        (weekly(eq(STATE, "KA"), eq(CITY, "Mysuru")), ((STATE, "KA"), (CITY, "Mysuru"))),
        (weekly(eq(CITY, "Mysuru")), None),  # a city alone skips its state
        (weekly(metric="orders.order_count"), None),  # another spec's metric
        (weekly(granularity=Granularity.MONTH), None),  # another grain
        (weekly(granularity=None), None),  # one total, not a series over time
        (weekly(Filter(member=STATE, op=FilterOp.IN, values=("KA", "TS"))), None),
        (weekly(eq("orders.payment_method", "upi")), None),  # not a level of the hierarchy
        (
            QueryIR(
                metrics=("orders.revenue",),
                dimensions=(STATE,),
                time=TimeWindow(
                    dimension="orders.order_date",
                    granularity=Granularity.WEEK,
                    period=RelativeRange(unit=Granularity.WEEK, count=12),
                ),
            ),
            None,
        ),
    ],
)
def test_a_question_matches_a_series_only_when_it_asks_about_one_over_time(
    ir: QueryIR, key: Any
) -> None:
    assert match_series(SPEC, ir) == key


# ------------------------------------------------------------------ the service


async def test_a_run_is_stored_and_read_back_whole() -> None:
    s = service()
    run = await s.run_one("weekly-revenue")
    fresh = ForecastService(s.pipeline, s.store, s.scenarios, s.explainer, s._model)
    assert await fresh.latest("weekly-revenue") == run  # loaded from the stored document
    summaries = await s.store.summaries()
    assert [x.spec_id for x in summaries] == ["weekly-revenue"]


async def test_the_catalog_lists_every_spec_published_or_not() -> None:
    s = service()
    await s.run_one("weekly-revenue")
    entries = {e.spec_id: e for e in await s.catalog()}
    assert set(entries) == {"weekly-revenue", "weekly-orders", "monthly-revenue"}
    weekly_ = entries["weekly-revenue"]
    assert weekly_.published is not None
    assert (weekly_.status, weekly_.series) == ("ok", 6)
    assert weekly_.flagged == 4
    assert (entries["weekly-orders"].status, entries["weekly-orders"].published) == (
        "not_published",
        None,
    )


async def test_running_everything_stores_each_spec() -> None:
    s = service()
    runs = await s.run()
    assert [r.spec.id for r in runs] == ["weekly-revenue", "weekly-orders", "monthly-revenue"]
    assert len(await s.store.summaries()) == 3


async def test_an_unknown_or_unpublished_spec_is_not_found() -> None:
    s = service()
    with pytest.raises(NotFoundError, match="no forecast series 'nope'"):
        await s.latest("nope")
    with pytest.raises(NotFoundError, match="hasn't been published yet"):
        await s.require("weekly-revenue")


async def test_scenarios_and_explanations_use_the_stored_run() -> None:
    s = service()
    await s.run_one("weekly-revenue")
    result = await s.scenario(
        "weekly-revenue",
        Scenario(
            name="KA +10%",
            adjustments=(Adjustment(kind="scale", value=0.1, segment={STATE: "KA"}),),
        ),
    )
    assert {d.key for d in result.moved} >= {(), ((STATE, "KA"),)}
    explanation = await s.explain("weekly-revenue", ())
    assert explanation.fallback  # the scripted model answers badly: the template
    assert "80% prediction interval" in explanation.range


async def test_a_chat_question_gets_its_series_forecast() -> None:
    s = service()
    assert await s.for_query(weekly()) is None  # nothing published yet
    await s.run_one("weekly-revenue")
    block = await s.for_query(weekly(eq(STATE, "KA"), eq(CITY, "Bengaluru")))
    assert block is not None
    assert (block.spec_id, block.label, block.model, block.fallback) == (
        "weekly-revenue",
        "state KA, city Bengaluru",
        "ets",
        False,
    )
    assert len(block.point) == len(block.periods) == 4
    assert {i.level for i in block.intervals} == {80, 95}
    assert json.loads(block.model_dump_json())["segment"] == {STATE: "KA", CITY: "Bengaluru"}
    assert await s.for_query(weekly(eq(STATE, "GA"))) is None  # no such series
