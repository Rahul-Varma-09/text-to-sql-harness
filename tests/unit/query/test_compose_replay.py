"""P3.8 answer composition through the real LLM factory on replayed responses (``LLM_MODE=
replay`` from .env.test; ``make record`` re-records against the live small model). Asserts what
any good answer satisfies: the guard accepts it on the first turn, it is detailed (a headline,
at least three findings) and the fixed sections follow."""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from app.llm import build_llm
from harness.config import Settings
from harness.core import FakeClock, InMemoryUsageSink
from harness.observability import Tracer
from harness.query import Composer, unsupported
from harness.semantic import YamlSemanticStore
from harness.skills import load_skill, parse_pins
from testkit.composition import (
    BY_CITY,
    BY_CITY_QUESTION,
    BY_CITY_ROWS,
    MONTHLY,
    MONTHLY_QUESTION,
    MONTHLY_ROWS,
    NOW,
    execution,
)

REPO = Path(__file__).resolve().parents[3]
MODEL = asyncio.run(YamlSemanticStore(REPO / "semantic" / "model").load())
CASES: list[tuple[str, dict[str, Any], Any]] = [
    (BY_CITY_QUESTION, BY_CITY, BY_CITY_ROWS),
    (MONTHLY_QUESTION, MONTHLY, MONTHLY_ROWS),
]


def composer_for(settings: Settings, usage: InMemoryUsageSink) -> Composer:
    llm = build_llm(settings, usage_sink=usage, clock=FakeClock(NOW), tracer=Tracer("llm"))
    query = settings.query
    skill = load_skill(
        REPO / settings.skills.dir, "answer-composition", parse_pins(settings.skills.pinned)
    )
    return Composer(
        llm,
        skill,
        max_tokens=query.compose_max_tokens,
        repair_max=query.compose_repair_max,
        preview_rows=query.compose_preview_rows,
        grouping=query.number_grouping,
        currency=query.currency_symbol or "",
    )


@pytest.mark.parametrize(("question", "ir", "rows"), CASES, ids=["by_city", "monthly"])
async def test_replayed_answers(
    llm_settings: Settings, question: str, ir: dict[str, Any], rows: Any
) -> None:
    usage = InMemoryUsageSink()
    composer = composer_for(llm_settings, usage)
    plan, done = execution(ir, rows, MODEL)
    answer = await composer.compose(question, plan, MODEL, done)
    assert (answer.fallback, answer.attempts, answer.rejected) == (False, 1, ())
    assert len(usage.records) == 1
    sheet = composer.fact_sheet(question, plan, MODEL, done)
    written = [answer.headline, *(s.body for s in answer.sections[:-2]), *answer.follow_ups]
    assert unsupported(written, sheet) == []
    findings = answer.sections[0]
    assert findings.title == "Key findings"
    assert findings.body.count("\n- ") >= 2  # three findings or more
    assert [s.title for s in answer.sections][-2:] == ["How this was calculated", "Caveats"]
    assert 1 <= len(answer.follow_ups) <= 3
