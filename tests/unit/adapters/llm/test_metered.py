"""Usage capture: one record per successful call, with source, latency and time."""

from datetime import UTC, datetime

import pytest

from adapter_llm import MeteredLlmClient
from harness.core import (
    FakeClock,
    FakeLlmClient,
    InMemoryUsageSink,
    LlmMessage,
    LlmRequest,
    LlmTier,
)

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def _request(purpose: str) -> LlmRequest:
    return LlmRequest(
        tier=LlmTier.FRONTIER,
        purpose=purpose,
        system="sys",
        messages=(LlmMessage(role="user", content="two words"),),
        max_tokens=10,
    )


async def test_usage_is_recorded_per_call() -> None:
    sink = InMemoryUsageSink()
    client = MeteredLlmClient(
        FakeLlmClient({"composer": "three word answer"}, model="m-1"),
        sink=sink,
        clock=FakeClock(NOW),
        source="replay",
    )
    await client.complete(_request("composer"))
    await client.complete(_request("composer"))
    assert len(sink.records) == 2
    record = sink.records[0]
    assert (record.purpose, record.tier, record.model, record.source) == (
        "composer",
        LlmTier.FRONTIER,
        "m-1",
        "replay",
    )
    assert (record.input_tokens, record.output_tokens) == (3, 3)
    assert record.stop_reason == "end_turn"
    assert record.recorded_at == NOW
    assert record.latency_ms >= 0


async def test_failed_calls_record_nothing() -> None:
    sink = InMemoryUsageSink()
    client = MeteredLlmClient(FakeLlmClient({}), sink=sink, clock=FakeClock(NOW), source="fake")
    with pytest.raises(LookupError):
        await client.complete(_request("unscripted"))
    assert sink.records == []


async def test_traced_call_is_one_span_with_usage_and_cost() -> None:
    from decimal import Decimal

    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    from harness.observability import ModelPrice, PriceTable, SpanAttr, Tracer, UsageCostRecorder

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    price = ModelPrice(
        input_per_mtok=Decimal(1),
        output_per_mtok=Decimal(1),
        cache_read_per_mtok=Decimal(0),
        cache_write_per_mtok=Decimal(0),
    )
    recorder = UsageCostRecorder(PriceTable(currency="USD", models={"m-1": price}))
    client = MeteredLlmClient(
        FakeLlmClient({"composer": "ok"}, model="m-1"),
        sink=recorder,
        clock=FakeClock(NOW),
        source="live",
        tracer=Tracer("llm", provider),
        adapters={LlmTier.FRONTIER: "anthropic"},
        models={LlmTier.FRONTIER: "m-1"},
    )
    await client.complete(_request("composer"))
    with pytest.raises(LookupError):
        await client.complete(_request("unscripted"))

    ok, failed = exporter.get_finished_spans()
    attributes = dict(ok.attributes or {})
    assert ok.name == "llm.complete"
    assert attributes[SpanAttr.LLM_PURPOSE] == "composer"
    assert attributes[SpanAttr.LLM_TIER] == "frontier"
    assert attributes[SpanAttr.GEN_AI_SYSTEM] == "anthropic"
    assert attributes[SpanAttr.GEN_AI_REQUEST_MODEL] == "m-1"
    assert attributes[SpanAttr.GEN_AI_RESPONSE_MODEL] == "m-1"
    assert attributes[SpanAttr.LLM_COST] == pytest.approx(0.000004)
    assert failed.status.status_code.name == "ERROR"
    assert SpanAttr.LLM_COST not in (failed.attributes or {})
