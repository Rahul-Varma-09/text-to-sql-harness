"""Usage capture: wraps any LlmClient, traces each call as one span, and sends one
UsageRecord per successful call to the UsageSink (which annotates that span with cost)."""

import time
from collections.abc import Mapping

from opentelemetry.util.types import AttributeValue

from harness.core import (
    Clock,
    LlmClient,
    LlmRequest,
    LlmResponse,
    LlmTier,
    UsageRecord,
    UsageSink,
    UsageSource,
)
from harness.observability import SpanAttr, Tracer


class MeteredLlmClient:
    def __init__(
        self,
        inner: LlmClient,
        *,
        sink: UsageSink,
        clock: Clock,
        source: UsageSource,
        tracer: Tracer | None = None,
        adapters: Mapping[LlmTier, str] | None = None,
        models: Mapping[LlmTier, str | None] | None = None,
    ) -> None:
        self._inner, self._sink, self._clock, self._source = inner, sink, clock, source
        self._tracer = tracer
        self._adapters = dict(adapters or {})
        self._models = dict(models or {})

    async def complete(self, request: LlmRequest) -> LlmResponse:
        if self._tracer is None:
            return await self._complete(request)
        with self._tracer.stage("complete", attributes=self._span_attributes(request)):
            return await self._complete(request)

    def _span_attributes(self, request: LlmRequest) -> dict[str, AttributeValue]:
        values: dict[str, AttributeValue] = {
            SpanAttr.LLM_PURPOSE: request.purpose,
            SpanAttr.LLM_TIER: request.tier.value,
            SpanAttr.LLM_SOURCE: self._source,
        }
        if adapter := self._adapters.get(request.tier):
            values[SpanAttr.GEN_AI_SYSTEM] = adapter
        if model := self._models.get(request.tier):
            values[SpanAttr.GEN_AI_REQUEST_MODEL] = model
        return values

    async def _complete(self, request: LlmRequest) -> LlmResponse:
        started = time.monotonic()
        response = await self._inner.complete(request)
        usage = response.usage
        self._sink.record(
            UsageRecord(
                purpose=request.purpose,
                tier=request.tier,
                model=response.model,
                source=self._source,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cache_read_tokens=usage.cache_read_tokens,
                cache_write_tokens=usage.cache_write_tokens,
                latency_ms=int((time.monotonic() - started) * 1000),
                stop_reason=response.stop_reason,
                recorded_at=self._clock.now(),
            )
        )
        return response
