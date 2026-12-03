"""Contract for the UsageSink port."""

from datetime import UTC, datetime

import pytest

from harness.core import LlmTier, UsageRecord, UsageSink

RECORD = UsageRecord(
    purpose="contract",
    tier=LlmTier.SMALL,
    model="contract-model",
    source="fake",
    input_tokens=10,
    output_tokens=2,
    cache_read_tokens=0,
    cache_write_tokens=0,
    latency_ms=5,
    stop_reason="end_turn",
    recorded_at=datetime(2026, 11, 30, tzinfo=UTC),
)


class UsageSinkContract:
    @pytest.fixture
    def sink(self) -> UsageSink:
        raise NotImplementedError("override the `sink` fixture")

    def test_satisfies_the_port(self, sink: UsageSink) -> None:
        assert isinstance(sink, UsageSink)

    def test_accepts_records_without_raising(self, sink: UsageSink) -> None:
        for _ in range(3):
            sink.record(RECORD)
