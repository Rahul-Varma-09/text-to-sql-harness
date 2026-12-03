"""UsageSink port: where per-call LLM usage goes. P0.6 adds cost and the OTLP-backed sink."""

from typing import Literal, Protocol, runtime_checkable

from pydantic import AwareDatetime, NonNegativeInt

from harness.core._base import CoreModel, NonEmptyStr
from harness.core.ports.llm import LlmTier

UsageSource = Literal["live", "replay", "fake"]


class UsageRecord(CoreModel):
    purpose: NonEmptyStr
    tier: LlmTier
    model: NonEmptyStr
    source: UsageSource
    """Where the answer came from; replayed and fake calls cost nothing."""
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    cache_read_tokens: NonNegativeInt
    cache_write_tokens: NonNegativeInt
    latency_ms: NonNegativeInt
    stop_reason: NonEmptyStr
    recorded_at: AwareDatetime


@runtime_checkable
class UsageSink(Protocol):
    def record(self, usage: UsageRecord) -> None:
        """Accept one record. Must be cheap and must not raise on valid input."""
        ...
