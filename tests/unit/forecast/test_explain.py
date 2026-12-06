"""Forecast explanation (P8.7): the fact sheet, the number and interval checks, the repair
turn and the template, on a scripted model."""

import asyncio
import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from app.container import build_container
from harness.config import Settings
from harness.core import (
    FakeLlmClient,
    Granularity,
    InMemoryCacheStore,
    LlmMessage,
    LlmRequest,
    SystemClock,
)
from harness.forecast import (
    EXPLAINER_SKILL,
    ForecastExplainer,
    ForecastRun,
    SeriesNode,
    SeriesSet,
    SeriesSpec,
    SetForecast,
    recent_actuals,
    states_interval,
)
from harness.forecast.explain import PURPOSE, unsupported
from harness.observability import Telemetry
from harness.semantic import YamlSemanticStore
from harness.skills import load_skill, parse_pins
from testkit.forecasts import CITY, PERIODS, RECENT_TOTAL, WEEKLY_REVENUE

REPO = Path(__file__).resolve().parents[3]
MODEL = asyncio.run(YamlSemanticStore(REPO / "semantic" / "model").load())


def explainer(llm: Any, settings: Settings, **kw: Any) -> ForecastExplainer:
    skill = load_skill(
        REPO / settings.skills.dir, EXPLAINER_SKILL, parse_pins(settings.skills.pinned)
    )
    return ForecastExplainer(
        llm, skill, max_tokens=2000, repair_max=1, grouping="international", currency="₹", **kw
    )


def answer(**parts: str) -> str:
    base = {
        "headline": "Weekly revenue is expected to hold steady.",
        "outlook": "The first week is forecast at ₹97,995.00.",
        "range": "There is an 80% chance the first week lands between ₹23,578.00 and ₹172,412.00.",
        "basis": "Exponential smoothing did better than copying last season in tests.",
        "caveats": "",
    }
    return json.dumps({**base, **parts})


# ------------------------------------------------------------------ the sheet


def test_the_sheet_states_the_forecast_its_ranges_and_why(settings: Settings) -> None:
    sheet = explainer(FakeLlmClient({}), settings).fact_sheet(
        WEEKLY_REVENUE, (), recent=RECENT_TOTAL, model=MODEL
    )
    text = sheet.text
    assert "Model published: ETS(A,N,N) - exponential smoothing (ETS)" in text
    assert "its error (MASE) was 0.87 against the baseline's 1.06, 18.3% lower" in text
    assert "Forecast for the first week (7 Dec 2026): ₹97,995.00" in text
    assert "80% prediction interval: ₹23,578.00 to ₹172,412.00" in text
    assert "95% prediction interval" in text
    assert "Forecast total over the 13 weeks: ₹1,315,013.50" in text
    assert "(the forecast is 2.0% higher)" in text  # computed here, never by the model
    assert sheet.levels == (80, 95)


def test_a_flagged_baseline_says_so_and_why(settings: Settings) -> None:
    sheet = explainer(FakeLlmClient({}), settings).fact_sheet(WEEKLY_REVENUE, CITY, model=MODEL)
    assert "naive - repeating the latest period" in sheet.text
    assert (
        "The baseline is published, flagged: no model beat the baseline in backtests." in sheet.text
    )
    assert "it is the flagged baseline" in sheet.text
    assert "reconciliation moved it a lot" in sheet.text


def test_a_series_without_a_forecast_cant_be_explained(settings: Settings) -> None:
    with pytest.raises(ValueError, match="no forecast for that series"):
        explainer(FakeLlmClient({}), settings).fact_sheet(WEEKLY_REVENUE, (("x", "y"),))


def test_the_interval_check_wants_a_level_and_both_bounds(settings: Settings) -> None:
    sheet = explainer(FakeLlmClient({}), settings).fact_sheet(WEEKLY_REVENUE, (), model=MODEL)
    assert states_interval("80% chance of ₹23,578.00 to ₹172,412.00.", sheet)
    assert not states_interval("Between ₹23,578.00 and ₹172,412.00.", sheet)  # no level
    assert not states_interval("An 80% chance of at least ₹23,578.00.", sheet)  # one bound
    assert not states_interval("A 70% chance of ₹23,578.00 to ₹172,412.00.", sheet)


# ------------------------------------------------------------------ the model's turn


async def test_a_good_answer_is_kept_on_the_first_turn(settings: Settings) -> None:
    llm = FakeLlmClient({PURPOSE: answer()})
    out = await explainer(llm, settings).explain(WEEKLY_REVENUE, (), model=MODEL)
    assert (out.fallback, out.attempts, out.rejected) == (False, 1, ())
    assert out.range.startswith("There is an 80% chance")
    request: LlmRequest = llm.calls[0]
    assert request.purpose == PURPOSE
    assert "Forecast for the first week" in request.messages[0].content


async def test_a_made_up_number_is_sent_back_once(settings: Settings) -> None:
    replies = iter([answer(outlook="Up 7.5% on last quarter."), answer()])
    llm = FakeLlmClient({PURPOSE: lambda _: next(replies)})
    out = await explainer(llm, settings).explain(WEEKLY_REVENUE, (), model=MODEL)
    assert (out.fallback, out.attempts, out.rejected) == (False, 2, ("7.5%",))
    assert 'These numbers are not in the fact sheet: "7.5%"' in llm.calls[1].messages[-1].content


async def test_an_answer_without_an_interval_is_sent_back_then_replaced(
    settings: Settings,
) -> None:
    llm = FakeLlmClient({PURPOSE: answer(range="It should land close to ₹97,995.00.")})
    ex = explainer(llm, settings)
    out = await ex.explain(WEEKLY_REVENUE, (), model=MODEL)
    assert "must state a prediction interval" in llm.calls[1].messages[-1].content
    assert (out.fallback, out.attempts, out.rejected) == (True, 2, ("no interval",))
    sheet = ex.fact_sheet(WEEKLY_REVENUE, (), model=MODEL)
    assert states_interval(out.range, sheet)  # the template always states the interval
    assert out.range == (
        "The 80% prediction interval for the week starting 7 Dec 2026 is ₹23,578.00 to "
        "₹172,412.00. For the week starting 1 Mar 2027 it is ₹11,233.75 to ₹196,067.75."
    )


@pytest.mark.parametrize("reply", ["not json", json.dumps({"headline": "only this"})])
async def test_a_broken_answer_falls_back_to_the_template(settings: Settings, reply: str) -> None:
    out = await explainer(FakeLlmClient({PURPOSE: reply}), settings).explain(
        WEEKLY_REVENUE, CITY, model=MODEL
    )
    assert out.fallback
    assert out.headline == (
        "Weekly revenue for state state_3, city city_12: ₹40,560.00 expected over the next "
        "13 weeks."
    )
    assert out.basis == (
        "The baseline is published, flagged: no model beat the baseline in backtests."
    )
    assert out.caveats == (
        "Reconciliation moved it a lot so the hierarchy adds up; it is the flagged baseline."
    )
    assert (
        unsupported(
            [out.headline, out.outlook, out.range],
            explainer(FakeLlmClient({}), settings).fact_sheet(WEEKLY_REVENUE, CITY, model=MODEL),
        )
        == []
    )


async def test_a_kept_explanation_is_reused(settings: Settings) -> None:
    llm = FakeLlmClient({PURPOSE: answer()})
    ex = explainer(llm, settings, cache=InMemoryCacheStore(SystemClock()), cache_ttl_s=60)
    first = await ex.explain(WEEKLY_REVENUE, (), model=MODEL)
    again = await ex.explain(WEEKLY_REVENUE, (), model=MODEL)
    assert len(llm.calls) == 1
    assert (again.headline, again.attempts) == (first.headline, 0)


# ------------------------------------------------------------------ helpers and wiring


def test_recent_actuals_are_the_last_horizon_of_history() -> None:
    values = tuple(float(v) for v in range(20))
    built = SeriesSet(
        spec_id="weekly-revenue",
        title="Weekly revenue",
        domain="sales",
        metric="orders.revenue",
        granularity=Granularity.WEEK,
        season=1,
        version="v",
        status="ok",
        periods=tuple(date(2026, 1, 5) for _ in range(20)),
        nodes=(SeriesNode(key=(), level=0, values=values, first=0, last=19, short=False),),
    )
    run = ForecastRun(
        spec=SeriesSpec(
            id="weekly-revenue",
            title="Weekly revenue",
            domain="sales",
            metric="orders.revenue",
            time="orders.order_date",
            granularity=Granularity.WEEK,
            lookback=20,
        ),
        built=built,
        selected=SetForecast(
            spec_id="weekly-revenue",
            version="v",
            status="ok",
            granularity=Granularity.WEEK,
            horizon=13,
        ),
        published=WEEKLY_REVENUE,
    )
    assert recent_actuals(run, ()) == [float(v) for v in range(7, 20)]
    assert recent_actuals(run, CITY) is None
    assert len(PERIODS) == 13


def test_the_container_builds_the_explainer(settings: Settings, telemetry: Telemetry) -> None:
    ex = build_container(settings, telemetry=telemetry).forecast_explainer
    assert ex.request([LlmMessage(role="user", content="facts")]).purpose == PURPOSE
