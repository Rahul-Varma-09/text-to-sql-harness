"""P8.7 explanations through the real LLM factory on replayed responses (``LLM_MODE=replay``
from .env.test; ``make record`` re-records against the live small model). Asserts what any
good explanation satisfies: accepted on the first turn, every number on the fact sheet, the
prediction interval always stated, all parts written, a flagged baseline called one."""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from app.llm import build_llm
from harness.config import Settings
from harness.core import FakeClock, InMemoryUsageSink
from harness.forecast import EXPLAINER_SKILL, ForecastExplainer, states_interval
from harness.forecast.explain import unsupported
from harness.observability import Tracer
from harness.semantic import YamlSemanticStore
from harness.skills import load_skill, parse_pins
from testkit.forecasts import CASES, NOW, WEEKLY_REVENUE

REPO = Path(__file__).resolve().parents[3]
MODEL = asyncio.run(YamlSemanticStore(REPO / "semantic" / "model").load())


def explainer_for(settings: Settings, usage: InMemoryUsageSink) -> ForecastExplainer:
    llm = build_llm(settings, usage_sink=usage, clock=FakeClock(NOW), tracer=Tracer("llm"))
    skill = load_skill(
        REPO / settings.skills.dir, EXPLAINER_SKILL, parse_pins(settings.skills.pinned)
    )
    return ForecastExplainer(
        llm,
        skill,
        max_tokens=settings.forecast.explain_max_tokens,
        repair_max=settings.forecast.explain_repair_max,
        grouping=settings.query.number_grouping,
        currency=settings.query.currency_symbol or "",
    )


@pytest.mark.parametrize(("key", "recent"), list(CASES.values()), ids=list(CASES))
async def test_replayed_explanations(llm_settings: Settings, key: Any, recent: Any) -> None:
    usage = InMemoryUsageSink()
    explainer = explainer_for(llm_settings, usage)
    out = await explainer.explain(WEEKLY_REVENUE, key, recent=recent, model=MODEL)
    sheet = explainer.fact_sheet(WEEKLY_REVENUE, key, recent=recent, model=MODEL)
    assert (out.fallback, out.attempts, out.rejected) == (False, 1, ())
    assert len(usage.records) == 1
    assert unsupported(out.texts(), sheet) == []
    assert states_interval(out.range, sheet)  # the interval, always
    assert all(part.strip() for part in [out.headline, out.outlook, out.range, out.basis])
    node = WEEKLY_REVENUE.node(key)
    assert node is not None
    if node.fallback:
        assert "baseline" in out.basis
