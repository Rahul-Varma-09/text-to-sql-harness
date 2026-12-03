"""Live LlmClient on the Anthropic Messages API (async SDK)."""

from collections.abc import Mapping
from typing import Any

import anthropic

from harness.core import (
    LlmRequest,
    LlmRequestError,
    LlmResponse,
    LlmTier,
    LlmUnavailableError,
    LlmUsage,
)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
"""API beta enabling ``fallbacks``: a refused request is re-run server-side on the model
Anthropic recommends for that refusal category."""


def request_params(request: LlmRequest, model: str) -> dict[str, Any]:
    """Messages API parameters for ``request``. Only set fields are sent."""
    params: dict[str, Any] = {
        "model": model,
        "max_tokens": request.max_tokens,
        "messages": [{"role": m.role, "content": m.content} for m in request.messages],
    }
    if request.system:
        params["system"] = request.system
    if request.stop:
        params["stop_sequences"] = list(request.stop)
    output_config: dict[str, Any] = {}
    if request.response_schema is not None:
        output_config["format"] = {"type": "json_schema", "schema": request.response_schema}
    if request.effort is not None:
        output_config["effort"] = request.effort
    if output_config:
        params["output_config"] = output_config
    return params


def to_response(message: Any) -> LlmResponse:
    """Map an SDK Message to LlmResponse. Thinking and other non-text blocks are dropped;
    a refusal comes back as ``stop_reason="refusal"`` with whatever text preceded it."""
    text = "".join(block.text for block in message.content if block.type == "text")
    usage = message.usage
    return LlmResponse(
        text=text,
        model=message.model,
        usage=LlmUsage(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=usage.cache_read_input_tokens or 0,
            cache_write_tokens=usage.cache_creation_input_tokens or 0,
        ),
        stop_reason=message.stop_reason or "unknown",
    )


class AnthropicLlmClient:
    def __init__(
        self,
        *,
        api_key: str,
        models: Mapping[LlmTier, str],
        timeout_s: float,
        max_retries: int,
        fallback_tiers: frozenset[LlmTier] = frozenset(),
        sdk: anthropic.AsyncAnthropic | None = None,
    ) -> None:
        missing = [tier.value for tier in LlmTier if not models.get(tier)]
        if missing:
            raise ValueError(f"no model ID configured for tier(s): {', '.join(missing)}")
        self._models = dict(models)
        self._fallback_tiers = fallback_tiers
        self._sdk = sdk or anthropic.AsyncAnthropic(
            api_key=api_key, timeout=timeout_s, max_retries=max_retries
        )

    async def complete(self, request: LlmRequest) -> LlmResponse:
        params = request_params(request, self._models[request.tier])
        try:
            if request.tier in self._fallback_tiers:
                message = await self._sdk.beta.messages.create(
                    **params, betas=[FALLBACK_BETA], fallbacks="default"
                )
            else:
                message = await self._sdk.messages.create(**params)
        except (anthropic.APIConnectionError, anthropic.RateLimitError) as exc:
            raise LlmUnavailableError(f"{request.purpose}: {type(exc).__name__}") from exc
        except anthropic.APIStatusError as exc:
            error = LlmUnavailableError if exc.status_code >= 500 else LlmRequestError
            raise error(f"{request.purpose}: HTTP {exc.status_code} {exc.message}") from exc
        return to_response(message)
