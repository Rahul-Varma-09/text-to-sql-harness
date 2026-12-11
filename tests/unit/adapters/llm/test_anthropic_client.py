"""AnthropicLlmClient maps requests and responses and translates errors, without network."""

from types import SimpleNamespace
from typing import Any

import anthropic
import httpx2
import pytest

from adapter_llm import FALLBACK_BETA, AnthropicLlmClient
from harness.core import (
    LlmMessage,
    LlmRequest,
    LlmRequestError,
    LlmTier,
    LlmUnavailableError,
)

MODELS = {LlmTier.SMALL: "small-model", LlmTier.FRONTIER: "frontier-model"}
HTTP_REQUEST = httpx2.Request("POST", "https://api.invalid/v1/messages")


def _message(**overrides: Any) -> SimpleNamespace:
    fields: dict[str, Any] = {
        "model": "small-model",
        "stop_reason": "end_turn",
        "content": [
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text="Hello "),
            SimpleNamespace(type="text", text="world"),
        ],
        "usage": SimpleNamespace(
            input_tokens=12,
            output_tokens=3,
            cache_read_input_tokens=None,
            cache_creation_input_tokens=7,
        ),
    }
    return SimpleNamespace(**(fields | overrides))


class _Endpoint:
    def __init__(self, reply: object) -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    async def create(self, **kwargs: Any) -> object:
        self.calls.append(kwargs)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


class _Sdk:
    def __init__(self, reply: object) -> None:
        self.messages = _Endpoint(reply)
        self.beta = SimpleNamespace(messages=_Endpoint(reply))


def _client(reply: object, fallback: bool = False) -> tuple[AnthropicLlmClient, _Sdk]:
    sdk = _Sdk(reply)
    client = AnthropicLlmClient(
        api_key="test",
        models=MODELS,
        timeout_s=5,
        max_retries=0,
        fallback_tiers=frozenset({LlmTier.FRONTIER}) if fallback else frozenset(),
        sdk=sdk,  # type: ignore[arg-type]
    )
    return client, sdk


def _request(**overrides: Any) -> LlmRequest:
    fields: dict[str, Any] = {
        "tier": LlmTier.SMALL,
        "purpose": "router",
        "messages": (LlmMessage(role="user", content="revenue by city"),),
        "max_tokens": 256,
    }
    return LlmRequest(**(fields | overrides))


async def test_minimal_request_sends_only_set_fields() -> None:
    client, sdk = _client(_message())
    await client.complete(_request())
    assert sdk.messages.calls == [
        {
            "model": "small-model",
            "max_tokens": 256,
            "messages": [{"role": "user", "content": "revenue by city"}],
        }
    ]


async def test_full_request_maps_system_stop_schema_and_effort() -> None:
    client, sdk = _client(_message())
    schema = {"type": "object", "properties": {}, "additionalProperties": False}
    await client.complete(
        _request(system="You route.", stop=("END",), response_schema=schema, effort="low")
    )
    (call,) = sdk.messages.calls
    assert call["system"] == "You route."
    assert call["stop_sequences"] == ["END"]
    assert call["output_config"] == {
        "format": {"type": "json_schema", "schema": schema},
        "effort": "low",
    }
    assert "temperature" not in call


async def test_response_keeps_text_only_and_maps_usage() -> None:
    client, _ = _client(_message())
    response = await client.complete(_request())
    assert response.text == "Hello world"
    assert response.model == "small-model"
    assert response.stop_reason == "end_turn"
    usage = response.usage
    assert (usage.input_tokens, usage.output_tokens) == (12, 3)
    assert (usage.cache_read_tokens, usage.cache_write_tokens) == (0, 7)


async def test_refusal_is_a_normal_response() -> None:
    client, _ = _client(_message(stop_reason="refusal", content=[]))
    response = await client.complete(_request())
    assert (response.text, response.stop_reason) == ("", "refusal")


async def test_frontier_opts_into_server_side_fallback() -> None:
    client, sdk = _client(_message(model="fallback-model"), fallback=True)
    response = await client.complete(_request(tier=LlmTier.FRONTIER))
    (call,) = sdk.beta.messages.calls
    assert call["model"] == "frontier-model"
    assert call["betas"] == [FALLBACK_BETA]
    assert call["fallbacks"] == "default"
    assert sdk.messages.calls == []
    assert response.model == "fallback-model"


async def test_small_tier_never_uses_fallback() -> None:
    client, sdk = _client(_message(), fallback=True)
    await client.complete(_request())
    assert sdk.beta.messages.calls == []
    assert len(sdk.messages.calls) == 1


def _status_error(cls: type[anthropic.APIStatusError], status: int) -> anthropic.APIStatusError:
    response = httpx2.Response(status, request=HTTP_REQUEST)
    return cls("boom", response=response, body=None)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (anthropic.APIConnectionError(request=HTTP_REQUEST), LlmUnavailableError),
        (anthropic.APITimeoutError(request=HTTP_REQUEST), LlmUnavailableError),
        (_status_error(anthropic.RateLimitError, 429), LlmUnavailableError),
        (_status_error(anthropic.InternalServerError, 500), LlmUnavailableError),
        (_status_error(anthropic.APIStatusError, 529), LlmUnavailableError),
        (_status_error(anthropic.BadRequestError, 400), LlmRequestError),
        (_status_error(anthropic.AuthenticationError, 401), LlmRequestError),
        (_status_error(anthropic.NotFoundError, 404), LlmRequestError),
    ],
)
async def test_errors_are_translated(error: Exception, expected: type[Exception]) -> None:
    client, _ = _client(error)
    with pytest.raises(expected, match="router"):
        await client.complete(_request())


def test_some_tier_needs_a_model() -> None:
    """A tier may be served elsewhere (an on-prem server), but the client must serve one."""
    with pytest.raises(ValueError, match="no model ID"):
        AnthropicLlmClient(api_key="k", models={}, timeout_s=5, max_retries=0)
    AnthropicLlmClient(api_key="k", models={LlmTier.SMALL: "m"}, timeout_s=5, max_retries=0)
