"""Builds the LlmClient that LLM_MODE selects. The composition root (app, workers) calls this;
the harness itself only ever sees the LlmClient port."""

from collections.abc import Mapping
from pathlib import Path

from adapter_llm.anthropic_client import AnthropicLlmClient
from adapter_llm.cassettes import CassetteKeys, CassetteStore, RecordingLlmClient, ReplayLlmClient
from adapter_llm.metered import MeteredLlmClient
from harness.config import LlmSettings
from harness.core import (
    Clock,
    FakeLlmClient,
    LlmClient,
    LlmTier,
    Responder,
    UsageSink,
    UsageSource,
)
from harness.observability import Tracer

SUPPORTED_ADAPTERS = frozenset({"anthropic"})


def _live(settings: LlmSettings, models: Mapping[LlmTier, str | None]) -> LlmClient:
    if settings.api_key is None:
        raise ValueError(f"LLM_MODE={settings.mode} needs LLM_API_KEY")
    return AnthropicLlmClient(
        api_key=settings.api_key.get_secret_value(),
        models={tier: model for tier, model in models.items() if model},
        timeout_s=settings.timeout_s,
        max_retries=settings.max_retries,
        fallback_tiers=(
            frozenset({LlmTier.FRONTIER}) if settings.frontier_refusal_fallback else frozenset()
        ),
    )


def build_llm_client(
    settings: LlmSettings,
    *,
    usage_sink: UsageSink,
    clock: Clock,
    fake_responses: Mapping[str, Responder] | None = None,
    tracer: Tracer | None = None,
) -> LlmClient:
    """With ``tracer``, every call is one ``llm.complete`` span carrying usage and cost."""
    adapters = {LlmTier.SMALL: settings.small_adapter, LlmTier.FRONTIER: settings.frontier_adapter}
    if unsupported := sorted(set(adapters.values()) - SUPPORTED_ADAPTERS):
        raise ValueError(f"unsupported LLM adapter(s): {', '.join(unsupported)}")
    models = {LlmTier.SMALL: settings.small_model, LlmTier.FRONTIER: settings.frontier_model}
    keys = CassetteKeys(adapters, models)
    store = CassetteStore(Path(settings.replay_dir))

    inner: LlmClient
    source: UsageSource
    match settings.mode:
        case "fake":
            inner, source = FakeLlmClient(fake_responses or {}), "fake"
        case "replay":
            inner, source = ReplayLlmClient(store, keys), "replay"
        case "live":
            inner, source = _live(settings, models), "live"
        case "record":
            inner, source = RecordingLlmClient(_live(settings, models), store, keys), "live"
    return MeteredLlmClient(
        inner,
        sink=usage_sink,
        clock=clock,
        source=source,
        tracer=tracer,
        adapters=adapters,
        models=models,
    )
