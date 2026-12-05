"""P7.8 narration through the real LLM factory on replayed responses (``LLM_MODE=replay`` from
.env.test; ``make record`` re-records against the live small model). Asserts what any good
narration satisfies: accepted on the first turn, every number on the fact sheet, all four
parts written, money called an estimate."""

import asyncio
from pathlib import Path

import pytest

from app.llm import build_llm
from harness.config import Settings
from harness.core import FakeClock, Finding, InMemoryUsageSink
from harness.insights import NARRATION_SKILL, Narrator
from harness.insights.narration import unsupported
from harness.observability import Tracer
from harness.semantic import YamlSemanticStore
from harness.skills import load_skill, parse_pins
from testkit.narration import CASES, NOW

REPO = Path(__file__).resolve().parents[3]
MODEL = asyncio.run(YamlSemanticStore(REPO / "semantic" / "model").load())


def narrator_for(settings: Settings, usage: InMemoryUsageSink) -> Narrator:
    llm = build_llm(settings, usage_sink=usage, clock=FakeClock(NOW), tracer=Tracer("llm"))
    skill = load_skill(
        REPO / settings.skills.dir, NARRATION_SKILL, parse_pins(settings.skills.pinned)
    )
    return Narrator(
        llm,
        skill,
        max_tokens=settings.insights.narrate_max_tokens,
        repair_max=settings.insights.narrate_repair_max,
        grouping=settings.query.number_grouping,
        currency=settings.query.currency_symbol or "",
    )


@pytest.mark.parametrize("finding", list(CASES.values()), ids=list(CASES))
async def test_replayed_narrations(llm_settings: Settings, finding: Finding) -> None:
    usage = InMemoryUsageSink()
    narrator = narrator_for(llm_settings, usage)
    out = await narrator.narrate(finding, MODEL)
    assert (out.fallback, out.attempts, out.rejected) == (False, 1, ())
    assert len(usage.records) == 1
    assert unsupported(out.texts(), narrator.fact_sheet(finding, MODEL)) == []
    assert all(part.strip() for part in out.texts())
    assert "estimate" in out.why_it_matters  # money is an estimate, never a booked loss
