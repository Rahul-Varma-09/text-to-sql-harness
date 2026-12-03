"""T2: the replay and metered clients pass the LlmClient contract."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from adapter_llm import (
    CassetteKeys,
    CassetteStore,
    MeteredLlmClient,
    RecordingLlmClient,
    ReplayLlmClient,
)
from harness.core import FakeClock, FakeLlmClient, InMemoryUsageSink, LlmClient, LlmRequest, LlmTier
from testkit.contracts import LlmClientContract

KEYS = CassetteKeys(
    {LlmTier.SMALL: "anthropic", LlmTier.FRONTIER: "anthropic"},
    {LlmTier.SMALL: "small", LlmTier.FRONTIER: "big"},
)


class TestReplayLlmClient(LlmClientContract):
    @pytest.fixture
    async def client(self, tmp_path: Path, llm_request: LlmRequest) -> LlmClient:
        store = CassetteStore(tmp_path)
        recorder = RecordingLlmClient(FakeLlmClient({"contract": "Hello"}), store, KEYS)
        await recorder.complete(llm_request)
        return ReplayLlmClient(store, KEYS)


class TestMeteredLlmClient(LlmClientContract):
    @pytest.fixture
    def client(self) -> LlmClient:
        return MeteredLlmClient(
            FakeLlmClient({"contract": "Hello"}),
            sink=InMemoryUsageSink(),
            clock=FakeClock(datetime(2026, 11, 30, tzinfo=UTC)),
            source="fake",
        )
