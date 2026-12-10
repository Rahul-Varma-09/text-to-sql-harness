"""The OpenAI-compatible client (on-prem: llama.cpp's llama-server, vLLM, Ollama) against a
mocked server answering the chat completions API."""

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from adapter_llm import OpenAiCompatLlmClient
from harness.core import LlmMessage, LlmRequest, LlmRequestError, LlmTier, LlmUnavailableError

BASE = "http://llm.test:8081/v1"
MODEL = "qwen2.5-7b-instruct"


def completion(content: str, finish: str = "stop", **extra: Any) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": MODEL,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": finish,
            }
        ],
        "usage": {"prompt_tokens": 42, "completion_tokens": 7, "total_tokens": 49},
        **extra,
    }


def client(
    handler: Callable[[httpx.Request], httpx.Response], **options: Any
) -> tuple[OpenAiCompatLlmClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    defaults: dict[str, Any] = {
        "base_urls": {LlmTier.SMALL: BASE, LlmTier.FRONTIER: BASE + "/"},
        "models": {LlmTier.SMALL: MODEL, LlmTier.FRONTIER: MODEL},
        "timeout_s": 5,
        "max_retries": 2,
        "retry_wait_s": 0,
    }
    return OpenAiCompatLlmClient(
        **(defaults | options), transport=httpx.MockTransport(record)
    ), seen


def request(**changes: Any) -> LlmRequest:
    base: dict[str, Any] = {
        "tier": LlmTier.SMALL,
        "purpose": "router",
        "system": "You route questions.",
        "messages": (LlmMessage(role="user", content="shipments by channel"),),
        "max_tokens": 64,
    }
    return LlmRequest(**(base | changes))


async def test_a_completion_is_sent_and_mapped() -> None:
    llm, seen = client(lambda r: httpx.Response(200, json=completion("L1")))
    response = await llm.complete(request(stop=("\n\n",)))
    assert str(seen[0].url) == BASE + "/chat/completions"
    body = json.loads(seen[0].content)
    assert body == {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": "You route questions."},
            {"role": "user", "content": "shipments by channel"},
        ],
        "max_tokens": 64,
        "stream": False,
        "stop": ["\n\n"],
    }
    assert "Authorization" not in seen[0].headers
    assert (response.text, response.model, response.stop_reason) == ("L1", MODEL, "end_turn")
    assert (response.usage.input_tokens, response.usage.output_tokens) == (42, 7)


async def test_a_response_schema_becomes_a_json_schema_format() -> None:
    schema = {"type": "object", "properties": {"route": {"type": "string"}}, "required": ["route"]}
    llm, seen = client(lambda r: httpx.Response(200, json=completion('{"route": "L1"}')))
    await llm.complete(request(response_schema=schema, effort="low"))
    body = json.loads(seen[0].content)
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "router", "schema": schema},
    }
    assert "effort" not in body
    assert "reasoning_effort" not in body


async def test_the_key_is_sent_as_a_bearer_token() -> None:
    llm, seen = client(lambda r: httpx.Response(200, json=completion("x")), api_key="local-key")
    await llm.complete(request())
    assert seen[0].headers["Authorization"] == "Bearer local-key"


@pytest.mark.parametrize(
    ("finish", "stop_reason"),
    [
        ("stop", "end_turn"),
        ("length", "max_tokens"),
        ("content_filter", "refusal"),
        (None, "unknown"),
    ],
)
async def test_finish_reasons_map_to_the_ports_words(finish: str | None, stop_reason: str) -> None:
    llm, _ = client(lambda r: httpx.Response(200, json=completion("x", finish=finish or "")))
    payload_finish = await llm.complete(request())
    assert payload_finish.stop_reason == stop_reason


async def test_thinking_in_the_content_is_dropped_and_cached_tokens_counted() -> None:
    body = completion("<think>\nlet me see\n</think>\n\nL2")
    body["usage"]["prompt_tokens_details"] = {"cached_tokens": 30}
    llm, _ = client(lambda r: httpx.Response(200, json=body))
    response = await llm.complete(request())
    assert response.text == "L2"
    assert (response.usage.input_tokens, response.usage.cache_read_tokens) == (12, 30)


async def test_a_loading_server_is_retried_then_answers() -> None:
    answers = iter(
        [
            httpx.Response(503, json={"error": {"message": "Loading model", "code": 503}}),
            httpx.Response(200, json=completion("L1")),
        ]
    )
    llm, seen = client(lambda r: next(answers))
    assert (await llm.complete(request())).text == "L1"
    assert len(seen) == 2


async def test_a_server_that_stays_down_is_unavailable() -> None:
    def down(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=r)

    llm, seen = client(down)
    with pytest.raises(LlmUnavailableError, match="router: ConnectError"):
        await llm.complete(request())
    assert len(seen) == 3  # one try and two retries


async def test_a_bad_request_is_not_retried_and_says_why() -> None:
    llm, seen = client(
        lambda r: httpx.Response(400, json={"error": {"message": "context size exceeded"}})
    )
    with pytest.raises(LlmRequestError, match="HTTP 400 context size exceeded"):
        await llm.complete(request())
    assert len(seen) == 1


@pytest.mark.parametrize(
    "answer",
    [httpx.Response(200, text="<html>proxy</html>"), httpx.Response(200, json={"choices": []})],
)
async def test_an_answer_that_isnt_a_completion_is_unavailable(answer: httpx.Response) -> None:
    llm, _ = client(lambda r: answer)
    with pytest.raises(LlmUnavailableError):
        await llm.complete(request())


async def test_only_configured_tiers_are_served() -> None:
    llm, _ = client(
        lambda r: httpx.Response(200, json=completion("x")),
        base_urls={LlmTier.SMALL: BASE},
        models={LlmTier.SMALL: MODEL},
    )
    with pytest.raises(LlmRequestError, match="no server for tier frontier"):
        await llm.complete(request(tier=LlmTier.FRONTIER))


async def test_the_prompt_never_appears_in_errors() -> None:
    llm, _ = client(lambda r: httpx.Response(500, text="boom"))
    with pytest.raises(LlmUnavailableError) as raised:
        await llm.complete(request())
    assert "shipments by channel" not in str(raised.value)
