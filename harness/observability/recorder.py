"""Usage and cost recorder: the production UsageSink.

For each LLM call it computes the cost, annotates the current span (the LLM call's span when
the client is traced), keeps running totals per (purpose, model, source), and forwards the
costed record to any downstream consumers (persistence and dashboards arrive in P10.5).
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from decimal import Decimal

from opentelemetry import trace

from harness.core import CoreModel, CurrencyCode, UsageRecord
from harness.observability.attributes import SpanAttr
from harness.observability.costs import PriceTable

log = logging.getLogger(__name__)


class CostedUsage(CoreModel):
    usage: UsageRecord
    cost: Decimal | None
    """List-price cost; None when the model has no price in the table."""
    currency: CurrencyCode
    billable: bool
    """Only live calls are billed; replayed and fake calls cost nothing."""


@dataclass
class UsageTotal:
    purpose: str
    model: str
    source: str
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    billed_cost: Decimal = Decimal(0)
    list_cost: Decimal = Decimal(0)
    """What the calls cost at list price, whatever their source: what a replayed run would
    have cost live (the agent evals' cost per answer, P9.8)."""
    unpriced_calls: int = 0


class UsageCostRecorder:
    def __init__(
        self,
        prices: PriceTable,
        *,
        forward: Sequence[Callable[[CostedUsage], None]] = (),
    ) -> None:
        self._prices = prices
        self._forward = tuple(forward)
        self._totals: dict[tuple[str, str, str], UsageTotal] = {}
        self._warned: set[str] = set()

    def record(self, usage: UsageRecord) -> None:
        cost = self._prices.cost_of(usage)
        if cost is None and usage.model not in self._warned:
            self._warned.add(usage.model)
            log.warning("no price for model %r in the LLM price table; cost unknown", usage.model)
        costed = CostedUsage(
            usage=usage,
            cost=cost,
            currency=self._prices.currency,
            billable=usage.source == "live",
        )
        self._annotate_span(costed)
        self._accumulate(costed)
        for consumer in self._forward:
            consumer(costed)

    def totals(self) -> list[UsageTotal]:
        return [self._totals[key] for key in sorted(self._totals)]

    def _annotate_span(self, costed: CostedUsage) -> None:
        span = trace.get_current_span()
        if not span.is_recording():
            return
        usage = costed.usage
        span.set_attributes(
            {
                SpanAttr.GEN_AI_RESPONSE_MODEL: usage.model,
                SpanAttr.GEN_AI_INPUT_TOKENS: usage.input_tokens,
                SpanAttr.GEN_AI_OUTPUT_TOKENS: usage.output_tokens,
                SpanAttr.LLM_CACHE_READ_TOKENS: usage.cache_read_tokens,
                SpanAttr.LLM_CACHE_WRITE_TOKENS: usage.cache_write_tokens,
                SpanAttr.LLM_SOURCE: usage.source,
                SpanAttr.LLM_STOP_REASON: usage.stop_reason,
                SpanAttr.LLM_LATENCY_MS: usage.latency_ms,
                SpanAttr.LLM_BILLABLE: costed.billable,
                SpanAttr.LLM_COST_CURRENCY: costed.currency,
            }
        )
        if costed.cost is not None:
            span.set_attribute(SpanAttr.LLM_COST, float(costed.cost))

    def _accumulate(self, costed: CostedUsage) -> None:
        usage = costed.usage
        key = (usage.purpose, usage.model, usage.source)
        total = self._totals.setdefault(key, UsageTotal(*key))
        total.calls += 1
        total.input_tokens += usage.input_tokens
        total.output_tokens += usage.output_tokens
        total.cache_read_tokens += usage.cache_read_tokens
        total.cache_write_tokens += usage.cache_write_tokens
        if costed.cost is None:
            total.unpriced_calls += 1
            return
        total.list_cost += costed.cost
        if costed.billable:
            total.billed_cost += costed.cost
