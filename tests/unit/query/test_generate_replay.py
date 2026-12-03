"""P3.4 IR generation through the real LLM factory on replayed responses (``LLM_MODE=replay``
from .env.test; ``make record`` re-records them against the live small model). Asserts only
what any good answer satisfies: the status, the members the question needs, the time window's
entity and the row limit, and that the IR passes validation."""

from pathlib import Path

import pytest

from app.llm import build_llm
from harness.config import Settings
from harness.core import FakeClock, InMemoryUsageSink
from harness.observability import Tracer
from harness.query import GenerationStatus, IRGenerator, validate_ir
from harness.skills import load_skill, parse_pins
from testkit.generation import CASES, TODAY, GenerationCase, retrieval_for
from testkit.routing import NOW

REPO = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("case", CASES, ids=[c.question for c in CASES])
async def test_replayed_generation(llm_settings: Settings, case: GenerationCase) -> None:
    usage = InMemoryUsageSink()
    llm = build_llm(llm_settings, usage_sink=usage, clock=FakeClock(NOW), tracer=Tracer("llm"))
    skills = llm_settings.skills
    skill = load_skill(REPO / skills.dir, "query-ir-generation", parse_pins(skills.pinned))
    query = llm_settings.query
    generator = IRGenerator(
        llm,
        skill,
        max_tokens=query.ir_max_tokens,
        repair_max=query.repair_max,
        max_rows=query.max_rows,
    )
    model, retrieval = await retrieval_for(case.question, llm_settings.retrieval)
    result = await generator.generate(retrieval, model, today=TODAY)

    assert result.status is case.status, (result.reason, result.issues)
    assert result.reason
    assert len(usage.records) == result.attempts
    if case.status is not GenerationStatus.OK:
        assert result.ir is None
        return
    ir = result.ir
    assert ir is not None
    assert not [i for i in validate_ir(ir, model, max_rows=query.max_rows) if i.severity == "error"]
    assert case.metrics <= set(ir.metrics)
    assert case.dimensions <= set(ir.dimensions)
    if case.time_entity is None:
        assert ir.time is None
    else:
        assert ir.time is not None
        assert ir.time.dimension.startswith(f"{case.time_entity}.")
    assert ir.limit == case.limit
