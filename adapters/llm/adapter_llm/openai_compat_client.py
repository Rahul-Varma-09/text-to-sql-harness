"""Live LlmClient on OpenAI's chat completions API, as on-prem servers speak it: llama.cpp's
``llama-server``, vLLM, Ollama, LM Studio, TGI.

``base_url`` is the server's OpenAI-compatible base, ending in ``/v1``; requests go to
``<base>/chat/completions``. Each tier may point at its own server. Answers are mapped to
the port's vocabulary: ``finish_reason`` ``stop`` -> ``end_turn``, ``length`` ->
``max_tokens``, ``content_filter`` -> ``refusal``.
"""

import asyncio
import re
from collections.abc import Mapping
from typing import Any

import httpx

from harness.core import (
    LlmRequest,
    LlmRequestError,
    LlmResponse,
    LlmTier,
    LlmUnavailableError,
    LlmUsage,
)

COMPLETIONS = "chat/completions"
"""Joined to the base URL (which ends in /v1)."""

STOP_REASONS = {"stop": "end_turn", "length": "max_tokens", "content_filter": "refusal"}

RETRY_STATUSES = frozenset({408, 409, 429, 500, 502, 503, 504})
"""503 includes llama-server answering while it still loads the model."""

_THINKING = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL)
"""Reasoning models served without a reasoning parser put their thinking in the content."""


def request_body(request: LlmRequest, model: str) -> dict[str, Any]:
    """The chat completions body for ``request``. Only set fields are sent; ``effort`` has
    no portable equivalent and is left out."""
    messages: list[dict[str, str]] = []
    if request.system:
        messages.append({"role": "system", "content": request.system})
    messages.extend({"role": m.role, "content": m.content} for m in request.messages)
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": request.max_tokens,
        "stream": False,
    }
    if request.stop:
        body["stop"] = list(request.stop)
    if request.response_schema is not None:
        # llama-server turns the schema into a grammar, so the answer always parses
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": request.purpose, "schema": request.response_schema},
        }
    return body


def to_response(payload: Any, model: str) -> LlmResponse:
    """Map a chat completion to LlmResponse; raises ``LlmUnavailableError`` on a body that
    isn't one (a proxy's error page, a half-loaded server)."""
    try:
        choice = payload["choices"][0]
        text = choice["message"].get("content") or ""
        finish = choice.get("finish_reason") or "unknown"
        usage = payload.get("usage") or {}
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
        return LlmResponse(
            text=_THINKING.sub("", text, count=1),
            model=payload.get("model") or model,
            usage=LlmUsage(
                input_tokens=max(int(usage.get("prompt_tokens") or 0) - int(cached), 0),
                output_tokens=int(usage.get("completion_tokens") or 0),
                cache_read_tokens=int(cached),
            ),
            stop_reason=STOP_REASONS.get(finish, finish),
        )
    except (KeyError, IndexError, TypeError, AttributeError, ValueError) as exc:
        raise LlmUnavailableError(f"unexpected chat completion body: {type(exc).__name__}") from exc


class OpenAiCompatLlmClient:
    def __init__(
        self,
        *,
        base_urls: Mapping[LlmTier, str],
        models: Mapping[LlmTier, str],
        timeout_s: float,
        max_retries: int,
        api_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        retry_wait_s: float = 0.5,
    ) -> None:
        missing = [t.value for t in base_urls if not models.get(t)]
        if missing:
            raise ValueError(f"no model configured for tier(s): {', '.join(missing)}")
        self._urls = {tier: url.rstrip("/") + "/" + COMPLETIONS for tier, url in base_urls.items()}
        self._models = dict(models)
        self._retries = max_retries
        self._wait = retry_wait_s
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._http = httpx.AsyncClient(timeout=timeout_s, headers=headers, transport=transport)

    @property
    def tiers(self) -> frozenset[LlmTier]:
        return frozenset(self._urls)

    async def complete(self, request: LlmRequest) -> LlmResponse:
        url = self._urls.get(request.tier)
        if url is None:
            raise LlmRequestError(f"{request.purpose}: no server for tier {request.tier}")
        model = self._models[request.tier]
        body = request_body(request, model)
        for attempt in range(self._retries + 1):
            last = attempt == self._retries
            try:
                response = await self._http.post(url, json=body)
            except httpx.TransportError as exc:  # refused, reset, timed out
                if last:
                    raise LlmUnavailableError(f"{request.purpose}: {type(exc).__name__}") from exc
            else:
                if response.is_success:
                    try:
                        payload = response.json()
                    except ValueError as exc:
                        raise LlmUnavailableError(f"{request.purpose}: answer isn't JSON") from exc
                    return to_response(payload, model)
                reason = f"{request.purpose}: HTTP {response.status_code} {_detail(response)}"
                if response.status_code not in RETRY_STATUSES:
                    raise LlmRequestError(reason)
                if last:
                    raise LlmUnavailableError(reason)
            await asyncio.sleep(self._wait * 2**attempt)
        raise AssertionError("unreachable")  # pragma: no cover

    async def aclose(self) -> None:
        await self._http.aclose()


def _detail(response: httpx.Response) -> str:
    """The server's error message, short; never the request (it holds the prompt)."""
    try:
        error = response.json().get("error")
        text = error.get("message") if isinstance(error, dict) else error
    except ValueError, AttributeError:
        text = response.text
    return str(text or "")[:200]
