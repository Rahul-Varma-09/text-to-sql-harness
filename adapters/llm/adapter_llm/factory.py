"""Builds the LlmClient that LLM_MODE selects. The composition root (app, workers) calls this;
the harness itself only ever sees the LlmClient port."""

from collections.abc import Mapping
from pathlib import Path

from adapter_llm.anthropic_client import AnthropicLlmClient
from adapter_llm.cassettes import CassetteKeys, CassetteStore, RecordingLlmClient, ReplayLlmClient
from adapter_llm.metered import MeteredLlmClient
from adapter_llm.openai_compat_client import OpenAiCompatLlmClient
from harness.config import LlmSettings
from harness.core import (
    Clock,
    FakeLlmClient,
    LlmClient,
    LlmRequest,
    LlmResponse,
    LlmTier,
    Responder,
    UsageSink,
    UsageSource,
)
from harness.observability import Tracer

SUPPORTED_ADAPTERS = frozenset({"anthropic", "openai_compat"})


class TieredLlmClient:
    """Sends each request to the client serving its tier (tiers may use different adapters)."""

    def __init__(self, clients: Mapping[LlmTier, LlmClient]) -> None:
        self._clients = dict(clients)

    async def complete(self, request: LlmRequest) -> LlmResponse:
        return await self._clients[request.tier].complete(request)


def _live(settings: LlmSettings, models: Mapping[LlmTier, str | None]) -> LlmClient:
    adapters = {LlmTier.SMALL: settings.small_adapter, LlmTier.FRONTIER: settings.frontier_adapter}
    clients: dict[LlmTier, LlmClient] = {}
    anthropic_tiers = [t for t, a in adapters.items() if a == "anthropic"]
    if anthropic_tiers:
        if settings.api_key is None:
            raise ValueError(f"LLM_MODE={settings.mode} needs LLM_API_KEY")
        client = AnthropicLlmClient(
            api_key=settings.api_key.get_secret_value(),
            models={t: m for t, m in models.items() if m and t in anthropic_tiers},
            timeout_s=settings.timeout_s,
            max_retries=settings.max_retries,
            fallback_tiers=(
                frozenset({LlmTier.FRONTIER}) & frozenset(anthropic_tiers)
                if settings.frontier_refusal_fallback
                else frozenset()
            ),
        )
        clients |= dict.fromkeys(anthropic_tiers, client)
    local_tiers = [t for t, a in adapters.items() if a == "openai_compat"]
    if local_tiers:
        urls = {
            LlmTier.SMALL: settings.small_base_url,
            LlmTier.FRONTIER: settings.frontier_base_url,
        }
        missing = [f"LLM_{t.value.upper()}_BASE_URL" for t in local_tiers if not urls[t]]
        if missing:
            raise ValueError(f"LLM_MODE={settings.mode} needs {', '.join(missing)}")
        local = OpenAiCompatLlmClient(
            base_urls={t: url for t in local_tiers if (url := urls[t])},
            models={t: m for t in local_tiers if (m := models[t])},
            timeout_s=settings.timeout_s,
            max_retries=settings.max_retries,
            api_key=settings.local_api_key.get_secret_value() if settings.local_api_key else None,
        )
        clients |= dict.fromkeys(local_tiers, local)
    return TieredLlmClient(clients)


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
