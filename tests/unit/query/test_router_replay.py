"""P3.2 lane decisions through the real LLM factory on replayed responses (``LLM_MODE=replay``
from .env.test; ``make record`` re-records them against the live small model). The cases are
clear-cut, so any good routing keeps them green."""

import pytest

from app.llm import build_llm
from harness.config import Settings
from harness.core import FakeClock, InMemoryUsageSink, QueryIR
from harness.observability import Tracer
from harness.query import InputGuard, PreviousTurn, Route, Router
from testkit.routing import CASES, NOW


@pytest.mark.parametrize(("question", "previous", "expected"), CASES)
async def test_replayed_lane_decisions(
    llm_settings: Settings, question: str, previous: PreviousTurn | None, expected: Route
) -> None:
    usage = InMemoryUsageSink()
    llm = build_llm(llm_settings, usage_sink=usage, clock=FakeClock(NOW), tracer=Tracer("llm"))
    query = llm_settings.query
    router = Router(
        llm, InputGuard(max_chars=query.max_question_chars), max_tokens=query.router_max_tokens
    )
    decision = await router.route(question, previous=previous)
    assert decision.route is expected, decision.reason
    assert not decision.fallback
    assert decision.reason
    assert (decision.clarification != "") is (expected is Route.CLARIFY)
    assert len(usage.records) == 1  # one small-model call per question


def test_the_cases_cover_every_route_the_model_can_take() -> None:
    assert {expected for _, _, expected in CASES} == set(Route)
    assert any(isinstance(p, PreviousTurn) and isinstance(p.ir, QueryIR) for _, p, _ in CASES)
