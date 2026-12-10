"""LlmClient adapters: live Anthropic and OpenAI-compatible (on-prem) clients, record/replay,
usage metering, factory."""

from adapter_llm.anthropic_client import FALLBACK_BETA, AnthropicLlmClient
from adapter_llm.cassettes import (
    Cassette,
    CassetteKeys,
    CassetteStore,
    RecordingLlmClient,
    ReplayLlmClient,
)
from adapter_llm.factory import SUPPORTED_ADAPTERS, TieredLlmClient, build_llm_client
from adapter_llm.metered import MeteredLlmClient
from adapter_llm.openai_compat_client import OpenAiCompatLlmClient

__all__ = [
    "FALLBACK_BETA",
    "SUPPORTED_ADAPTERS",
    "AnthropicLlmClient",
    "Cassette",
    "CassetteKeys",
    "CassetteStore",
    "MeteredLlmClient",
    "OpenAiCompatLlmClient",
    "RecordingLlmClient",
    "ReplayLlmClient",
    "TieredLlmClient",
    "build_llm_client",
]
