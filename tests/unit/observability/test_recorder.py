"""UsageCostRecorder: costs, billing, totals, span annotation and forwarding."""

import logging
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from harness.core import LlmTier, UsageRecord, UsageSource
from harness.observability import (
    CostedUsage,
    ModelPrice,
    PriceTable,
    SpanAttr,
    Telemetry,
    Tracer,
    UsageCostRecorder,
)

PRICES = PriceTable(
    currency="USD",
    models={
        "m": ModelPrice(
            input_per_mtok=Decimal("1"),
            output_per_mtok=Decimal("5"),
            cache_read_per_mtok=Decimal("0.1"),
            cache_write_per_mtok=Decimal("1.25"),
        )
    },
)


def _usage(source: UsageSource = "live", model: str = "m", purpose: str = "router") -> UsageRecord:
    return UsageRecord(
        purpose=purpose,
        tier=LlmTier.SMALL,
        model=model,
        source=source,
        input_tokens=1_000,
        output_tokens=200,
        cache_read_tokens=0,
        cache_write_tokens=0,
        latency_ms=40,
        stop_reason="end_turn",
        recorded_at=datetime(2026, 11, 30, tzinfo=UTC),
    )


def test_only_live_calls_are_billed() -> None:
    forwarded: list[CostedUsage] = []
    recorder = UsageCostRecorder(PRICES, forward=[forwarded.append])
    recorder.record(_usage("live"))
    recorder.record(_usage("replay"))
    live, replay = forwarded
    assert (live.cost, live.billable) == (Decimal("0.002"), True)
    assert (replay.cost, replay.billable) == (Decimal("0.002"), False)  # list price, not billed


def test_totals_group_by_purpose_model_and_source() -> None:
    recorder = UsageCostRecorder(PRICES)
    recorder.record(_usage("live"))
    recorder.record(_usage("live"))
    recorder.record(_usage("replay"))
    recorder.record(_usage("live", purpose="composer"))
    totals = {(t.purpose, t.source): t for t in recorder.totals()}
    router_live = totals[("router", "live")]
    assert (router_live.calls, router_live.input_tokens, router_live.billed_cost) == (
        2,
        2_000,
        Decimal("0.004"),
    )
    assert totals[("router", "replay")].billed_cost == 0
    assert totals[("composer", "live")].calls == 1


def test_unpriced_model_warns_once(caplog: pytest.LogCaptureFixture) -> None:
    recorder = UsageCostRecorder(PRICES)
    with caplog.at_level(logging.WARNING):
        recorder.record(_usage(model="mystery"))
        recorder.record(_usage(model="mystery"))
    assert [r.message for r in caplog.records].count(
        "no price for model 'mystery' in the LLM price table; cost unknown"
    ) == 1
    (total,) = recorder.totals()
    assert (total.unpriced_calls, total.billed_cost) == (2, Decimal(0))


def test_current_span_is_annotated(telemetry: Telemetry, spans: InMemorySpanExporter) -> None:
    recorder = UsageCostRecorder(PRICES)
    with Tracer("llm", telemetry.provider).stage("complete"):
        recorder.record(_usage())
    attributes = dict(spans.get_finished_spans()[0].attributes or {})
    assert attributes[SpanAttr.GEN_AI_INPUT_TOKENS] == 1_000
    assert attributes[SpanAttr.GEN_AI_OUTPUT_TOKENS] == 200
    assert attributes[SpanAttr.LLM_COST] == pytest.approx(0.002)
    assert attributes[SpanAttr.LLM_COST_CURRENCY] == "USD"
    assert attributes[SpanAttr.LLM_BILLABLE] is True


def test_recording_outside_a_span_is_fine() -> None:
    UsageCostRecorder(PRICES).record(_usage())
