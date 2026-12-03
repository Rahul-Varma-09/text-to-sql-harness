"""T5: the live Anthropic client passes the LlmClient contract. Costs money; skipped
unless LLM_API_KEY is set (`make test-eval`)."""

from pathlib import Path

import pytest

from adapter_llm import AnthropicLlmClient
from harness.config import load_settings
from harness.core import LlmClient, LlmTier
from testkit.contracts import LlmClientContract

REPO_ROOT = Path(__file__).resolve().parents[2]


class TestAnthropicLlmClientLive(LlmClientContract):
    @pytest.fixture
    def client(self) -> LlmClient:
        llm = load_settings(REPO_ROOT / ".env.test").llm
        if llm.api_key is None or not (llm.small_model and llm.frontier_model):
            pytest.skip("LLM_API_KEY not set; live LLM contract skipped")
        return AnthropicLlmClient(
            api_key=llm.api_key.get_secret_value(),
            models={LlmTier.SMALL: llm.small_model, LlmTier.FRONTIER: llm.frontier_model},
            timeout_s=llm.timeout_s,
            max_retries=llm.max_retries,
        )
