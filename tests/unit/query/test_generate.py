"""P3.4 IR generation on a scripted model: what it sends, repair turns with the validator's
findings, giving up, and the structured-output schema (only keywords the API accepts, and
every valid QueryIR fits it)."""

import asyncio
import json
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from harness.config import load_settings
from harness.core import (
    FakeLlmClient,
    InMemoryVectorStore,
    LlmRequest,
    QueryIR,
    SemanticModel,
    SourceUnavailableError,
)
from harness.observability import Tracer
from harness.query import GenerationStatus, IRGenerator, IRIssueCode, Retrieval, Retriever
from harness.query.generate import PURPOSE, RESPONSE_SCHEMA
from harness.semantic import CardIndex, build_cards
from harness.skills import load_skill
from testkit.semantic import load_starter

REPO = Path(__file__).resolve().parents[3]
SETTINGS = load_settings(REPO / ".env.test")
SKILL = load_skill(REPO / "skills", "query-ir-generation", {"query-ir-generation": "1.1.0"})
TODAY = date(2026, 12, 2)


async def _lab() -> tuple[SemanticModel, Retrieval]:
    model = await load_starter()  # nothing certified: uncertified metrics draw a warning
    cards = CardIndex(InMemoryVectorStore())
    await cards.rebuild(build_cards(model))
    retrieval = await Retriever(cards, None, SETTINGS.retrieval).retrieve(
        "total sales by payment method this quarter", model
    )
    return model, retrieval


MODEL, RETRIEVAL = asyncio.run(_lab())

GOOD_IR: dict[str, Any] = {
    "version": 1,
    "metrics": ["orders.revenue"],
    "dimensions": ["orders.payment_method"],
    "filters": [],
    "time": {
        "dimension": "orders.order_date",
        "period": {"kind": "relative", "unit": "quarter", "count": 1, "include_current": True},
        "granularity": None,
    },
    "order_by": [],
    "limit": None,
}


def _ok(ir: dict[str, Any]) -> str:
    return json.dumps({"status": "ok", "reason": "Revenue per payment method.", "query": ir})


def _scripted(*answers: str | Exception) -> Callable[[LlmRequest], str]:
    replies: Iterator[str | Exception] = iter(answers)

    def reply(_: LlmRequest) -> str:
        answer = next(replies)
        if isinstance(answer, Exception):
            raise answer
        return answer

    return reply


def _generator(
    *answers: str | Exception, repair_max: int = 2, tracer: Tracer | None = None
) -> tuple[IRGenerator, FakeLlmClient]:
    llm = FakeLlmClient({PURPOSE: _scripted(*answers)}, model="small-model")
    generator = IRGenerator(
        llm, SKILL, max_tokens=1500, repair_max=repair_max, max_rows=10_000, tracer=tracer
    )
    return generator, llm


async def test_a_valid_answer_is_taken_on_the_first_turn() -> None:
    generator, llm = _generator(_ok(GOOD_IR))
    result = await generator.generate(RETRIEVAL, MODEL, today=TODAY)
    assert result.status is GenerationStatus.OK
    assert result.ir == QueryIR.model_validate(GOOD_IR)
    assert (result.attempts, result.model, result.skill) == (1, "small-model", SKILL.ref)
    assert result.skill_hash == SKILL.content_hash
    assert [i.code for i in result.issues] == [IRIssueCode.UNCERTIFIED_METRIC]  # a warning
    (request,) = llm.calls
    assert request.system == SKILL.instructions
    assert request.response_schema == RESPONSE_SCHEMA
    prompt = request.messages[0].content
    assert prompt.startswith("Today: 2026-12-02\nRow limit: 10000\n")
    assert "Question: total sales by payment method this quarter" in prompt
    assert RETRIEVAL.text in prompt


async def test_errors_go_back_to_the_model_until_fixed() -> None:
    wrong = {**GOOD_IR, "metrics": ["orders.sales"]}
    generator, llm = _generator(_ok(wrong), _ok(GOOD_IR))
    result = await generator.generate(RETRIEVAL, MODEL, today=TODAY)
    assert (result.status, result.attempts) == (GenerationStatus.OK, 2)
    second = llm.calls[1]
    assert [m.role for m in second.messages] == ["user", "assistant", "user"]
    assert second.messages[1].content == _ok(wrong)
    repair = second.messages[2].content
    assert "- metrics[0]: " in repair
    assert "Did you mean: orders.revenue" in repair


async def test_shape_errors_are_repaired_too() -> None:
    generator, llm = _generator(
        json.dumps({"status": "ok", "reason": "", "query": None}), _ok(GOOD_IR)
    )
    result = await generator.generate(RETRIEVAL, MODEL, today=TODAY)
    assert (result.status, result.attempts) == (GenerationStatus.OK, 2)
    assert "- query: " in llm.calls[1].messages[2].content


async def test_it_gives_up_after_the_repair_turns() -> None:
    wrong = _ok({**GOOD_IR, "metrics": ["orders.sales"]})
    generator, llm = _generator(wrong, wrong, repair_max=1)
    result = await generator.generate(RETRIEVAL, MODEL, today=TODAY)
    assert (result.status, result.attempts, result.ir) == (GenerationStatus.INVALID, 2, None)
    assert [i.code for i in result.issues] == [IRIssueCode.UNKNOWN_MEMBER]
    assert len(llm.calls) == 2


async def test_cannot_answer_is_passed_on() -> None:
    answer = json.dumps(
        {"status": "cannot_answer", "reason": " Attendance is not modelled. ", "query": None}
    )
    generator, _ = _generator(answer)
    result = await generator.generate(RETRIEVAL, MODEL, today=TODAY)
    assert (result.status, result.reason, result.ir) == (
        GenerationStatus.CANNOT_ANSWER,
        "Attendance is not modelled.",
        None,
    )


@pytest.mark.parametrize(
    "answer",
    ["not json", "word " * 2000, SourceUnavailableError("model down")],
)
async def test_a_failed_call_is_reported(answer: str | Exception) -> None:
    generator, _ = _generator(answer)
    result = await generator.generate(RETRIEVAL, MODEL, today=TODAY)
    assert (result.status, result.attempts, result.ir) == (GenerationStatus.FAILED, 1, None)
    assert result.reason


async def test_one_span_with_status_and_attempts() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    generator, _ = _generator(
        _ok({**GOOD_IR, "limit": 50_000}), _ok(GOOD_IR), tracer=Tracer("query", provider)
    )
    await generator.generate(RETRIEVAL, MODEL, today=TODAY, session_id="s1")
    (span,) = exporter.get_finished_spans()
    assert span.name == "query.ir_generation"
    assert span.attributes is not None
    assert span.attributes["t2s.ir.status"] == "ok"
    assert span.attributes["t2s.ir.attempts"] == 2
    assert span.attributes["t2s.skill"] == "query-ir-generation@1.1.0"


# ------------------------------------------------------------------ the response schema

ALLOWED = {
    "type",
    "properties",
    "required",
    "additionalProperties",
    "items",
    "enum",
    "const",
    "anyOf",
    "allOf",
    "$ref",
    "$defs",
    "description",
    "format",
}


def _nodes(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        for key, value in node.items():
            if key in {"properties", "$defs"}:
                for child in value.values():
                    yield from _nodes(child)
            else:
                yield from _nodes(value)
    elif isinstance(node, list):
        for child in node:
            yield from _nodes(child)


def test_the_schema_uses_only_what_structured_outputs_accept() -> None:
    for node in _nodes(RESPONSE_SCHEMA):
        assert set(node) <= ALLOWED, set(node) - ALLOWED
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert node["required"] == list(node["properties"])
    jsonschema.Draft202012Validator.check_schema(RESPONSE_SCHEMA)


members = st.from_regex(r"[a-z][a-z0-9_]{0,8}\.[a-z][a-z0-9_]{0,8}", fullmatch=True)
scalars = st.one_of(
    st.text(max_size=5),
    st.integers(),
    st.floats(allow_nan=False, allow_infinity=False),
    st.booleans(),
)
periods = st.one_of(
    st.builds(
        lambda a, b: {"kind": "absolute", "start": min(a, b), "end": max(a, b)},
        st.dates(),
        st.dates(),
    ),
    st.fixed_dictionaries(
        {
            "kind": st.just("relative"),
            "unit": st.sampled_from(["day", "week", "month", "quarter", "year"]),
            "count": st.integers(min_value=1, max_value=500),
            "include_current": st.booleans(),
        }
    ),
)


@st.composite
def queries(draw: st.DrawFn) -> QueryIR:
    metrics = draw(st.lists(members, max_size=3, unique=True))
    dimensions = draw(st.lists(members.filter(lambda m: m not in metrics), max_size=3, unique=True))
    if not metrics and not dimensions:
        metrics = ["orders.revenue"]
    time = draw(
        st.none()
        | st.fixed_dictionaries(
            {
                "dimension": members.filter(lambda m: m not in dimensions),
                "period": periods,
                "granularity": st.none() | st.sampled_from(["day", "month"]),
            }
        )
    )
    filters = draw(
        st.lists(
            st.fixed_dictionaries(
                {
                    "member": members,
                    "op": st.just("in"),
                    "values": st.lists(scalars, min_size=1, max_size=3),
                }
            ),
            max_size=2,
        )
    )
    selected = [*metrics, *dimensions]
    order_by = draw(
        st.lists(
            st.fixed_dictionaries(
                {"member": st.sampled_from(selected), "direction": st.sampled_from(["asc", "desc"])}
            ),
            max_size=1,
        )
    )
    return QueryIR.model_validate(
        {
            "metrics": metrics,
            "dimensions": dimensions,
            "filters": filters,
            "time": time,
            "order_by": order_by,
            "limit": draw(st.none() | st.integers(min_value=1, max_value=10_000)),
        }
    )


# the same 20 examples every run, no replay from the local example database: replaying saved
# examples made this intermittently fail with FlakyStrategyDefinition, unrelated to the code
@settings(
    max_examples=20,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
    derandomize=True,
    database=None,
)
@given(queries())
def test_every_valid_query_fits_the_schema(ir: QueryIR) -> None:
    answer = {"status": "ok", "reason": "", "query": ir.model_dump(mode="json")}
    jsonschema.validate(answer, RESPONSE_SCHEMA)
    assert QueryIR.model_validate(answer["query"]) == ir  # and reads back the same
