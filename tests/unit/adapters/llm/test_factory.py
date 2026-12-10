"""build_llm_client wires the client LLM_MODE selects, always metered."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from adapter_llm import (
    AnthropicLlmClient,
    MeteredLlmClient,
    OpenAiCompatLlmClient,
    RecordingLlmClient,
    ReplayLlmClient,
    TieredLlmClient,
    build_llm_client,
)
from harness.config import LlmSettings, load_settings
from harness.core import (
    FakeClock,
    FakeLlmClient,
    InMemoryUsageSink,
    LlmMessage,
    LlmRequest,
    LlmTier,
    ReplayMissError,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
CLOCK = FakeClock(datetime(2026, 11, 30, tzinfo=UTC))


def _settings(**changes: object) -> LlmSettings:
    base = load_settings(REPO_ROOT / ".env.test", environ={}).llm
    return base.model_copy(update=changes)


def _inner(client: object) -> object:
    assert isinstance(client, MeteredLlmClient)
    return client._inner


def _request() -> LlmRequest:
    return LlmRequest(
        tier=LlmTier.SMALL,
        purpose="router",
        messages=(LlmMessage(role="user", content="hi"),),
        max_tokens=8,
    )


async def test_fake_mode_uses_scripted_responses() -> None:
    sink = InMemoryUsageSink()
    client = build_llm_client(
        _settings(mode="fake"), usage_sink=sink, clock=CLOCK, fake_responses={"router": "L1"}
    )
    assert isinstance(_inner(client), FakeLlmClient)
    assert (await client.complete(_request())).text == "L1"
    assert sink.records[0].source == "fake"


async def test_replay_mode_reads_recordings_and_misses_loudly(tmp_path: Path) -> None:
    client = build_llm_client(
        _settings(replay_dir=str(tmp_path)), usage_sink=InMemoryUsageSink(), clock=CLOCK
    )
    assert isinstance(_inner(client), ReplayLlmClient)
    with pytest.raises(ReplayMissError):
        await client.complete(_request())


def test_live_mode_builds_the_anthropic_client_without_calling_it() -> None:
    from pydantic import SecretStr

    client = build_llm_client(
        _settings(mode="live", api_key=SecretStr("k")), usage_sink=InMemoryUsageSink(), clock=CLOCK
    )
    inner = _inner(client)
    assert isinstance(inner, TieredLlmClient)
    anthropic = inner._clients[LlmTier.FRONTIER]
    assert isinstance(anthropic, AnthropicLlmClient)
    assert inner._clients[LlmTier.SMALL] is anthropic
    assert anthropic._fallback_tiers == {LlmTier.FRONTIER}


def test_tiers_can_run_on_an_on_prem_server() -> None:
    client = build_llm_client(
        _settings(
            mode="live",
            small_adapter="openai_compat",
            small_model="qwen2.5-7b-instruct",
            small_base_url="http://llm.test:8081/v1",
            frontier_adapter="openai_compat",
            frontier_model="qwen2.5-32b-instruct",
            frontier_base_url="http://llm.test:8082/v1",
        ),
        usage_sink=InMemoryUsageSink(),
        clock=CLOCK,
    )
    inner = _inner(client)
    assert isinstance(inner, TieredLlmClient)
    local = inner._clients[LlmTier.SMALL]
    assert isinstance(local, OpenAiCompatLlmClient)
    assert inner._clients[LlmTier.FRONTIER] is local
    assert local._urls == {
        LlmTier.SMALL: "http://llm.test:8081/v1/chat/completions",
        LlmTier.FRONTIER: "http://llm.test:8082/v1/chat/completions",
    }


def test_one_tier_local_and_one_on_anthropic() -> None:
    from pydantic import SecretStr

    client = build_llm_client(
        _settings(
            mode="live",
            api_key=SecretStr("k"),
            small_adapter="openai_compat",
            small_model="qwen2.5-7b-instruct",
            small_base_url="http://llm.test:8081/v1",
        ),
        usage_sink=InMemoryUsageSink(),
        clock=CLOCK,
    )
    inner = _inner(client)
    assert isinstance(inner, TieredLlmClient)
    assert isinstance(inner._clients[LlmTier.SMALL], OpenAiCompatLlmClient)
    assert isinstance(inner._clients[LlmTier.FRONTIER], AnthropicLlmClient)


def test_a_local_tier_needs_its_server() -> None:
    with pytest.raises(ValueError, match="LLM_SMALL_BASE_URL"):
        build_llm_client(
            _settings(
                mode="live",
                small_adapter="openai_compat",
                frontier_adapter="openai_compat",
                frontier_base_url="http://llm.test:8081/v1",
            ),
            usage_sink=InMemoryUsageSink(),
            clock=CLOCK,
        )


def test_record_mode_wraps_the_live_client() -> None:
    from pydantic import SecretStr

    client = build_llm_client(
        _settings(mode="record", api_key=SecretStr("k"), frontier_refusal_fallback=False),
        usage_sink=InMemoryUsageSink(),
        clock=CLOCK,
    )
    assert isinstance(_inner(client), RecordingLlmClient)


def test_unsupported_adapter_is_refused() -> None:
    with pytest.raises(ValueError, match="openai"):
        build_llm_client(
            _settings(small_adapter="openai"), usage_sink=InMemoryUsageSink(), clock=CLOCK
        )
