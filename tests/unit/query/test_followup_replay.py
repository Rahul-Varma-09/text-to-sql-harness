"""P3.9 follow-up deltas through the real LLM factory on replayed responses (``LLM_MODE=replay``
from .env.test; ``make record`` re-records them). Asserts what any good delta gives: the
breakdown, the city filter and the period the follow-up asks for, with the rest carried over."""

from pathlib import Path
from typing import Any

import pytest

from app.llm import build_llm
from harness.config import Settings
from harness.core import FakeClock, InMemoryUsageSink, RelativeRange
from harness.observability import Tracer
from harness.query import DeltaGenerator, FollowUpStatus
from harness.skills import load_skill, parse_pins
from testkit.followups import BASE, BASE_QUESTION, CASES, TODAY, follow_up_retrieval
from testkit.routing import NOW

REPO = Path(__file__).resolve().parents[3]


def generator_for(settings: Settings, usage: InMemoryUsageSink) -> DeltaGenerator:
    llm = build_llm(settings, usage_sink=usage, clock=FakeClock(NOW), tracer=Tracer("llm"))
    skill = load_skill(
        REPO / settings.skills.dir, "query-ir-delta", parse_pins(settings.skills.pinned)
    )
    query = settings.query
    return DeltaGenerator(
        llm,
        skill,
        max_tokens=query.delta_max_tokens,
        repair_max=query.repair_max,
        max_rows=query.max_rows,
    )


@pytest.mark.parametrize(("follow_up", "expected"), CASES, ids=[c[0] for c in CASES])
async def test_replayed_follow_ups(
    llm_settings: Settings, follow_up: str, expected: dict[str, Any]
) -> None:
    usage = InMemoryUsageSink()
    model, retrieval = await follow_up_retrieval(follow_up, llm_settings.retrieval)
    result = await generator_for(llm_settings, usage).generate(
        follow_up, BASE_QUESTION, BASE, retrieval, model, today=TODAY
    )
    assert result.status is FollowUpStatus.OK, (result.reason, result.issues)
    assert len(usage.records) == result.attempts
    ir = result.ir
    assert ir is not None
    assert ir.metrics == BASE.metrics
    assert ir.dimensions == expected["dimensions"]
    (city,) = [f for f in ir.filters if f.member == "shipments.customer_city"]
    assert city.values == expected["city"]
    assert ir.time is not None
    assert BASE.time is not None
    assert ir.time.dimension == BASE.time.dimension
    if "period_unit" in expected:
        assert isinstance(ir.time.period, RelativeRange)
        assert ir.time.period.unit.value == expected["period_unit"]
    else:
        assert ir.time == BASE.time
