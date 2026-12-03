"""LLM port. Adapters (P0.5) implement it in live, replay and fake modes."""

from enum import StrEnum
from typing import Literal, Protocol, runtime_checkable

from pydantic import ConfigDict, Field, JsonValue, NonNegativeInt, PositiveInt

from harness.core._base import CoreModel, NonEmptyStr

LLM_ENTRY_POINT_GROUP = "t2s.llm"
"""Entry-point group whose ``default`` factory builds the LlmClient from LlmSettings."""


class LlmTier(StrEnum):
    """Model tier; settings map each to a model ID (LLM_SMALL_MODEL, LLM_FRONTIER_MODEL)."""

    SMALL = "small"
    FRONTIER = "frontier"


_VERBATIM = ConfigDict(str_strip_whitespace=False)
"""Prompts and completions are passed through exactly; whitespace can matter."""


class LlmMessage(CoreModel):
    model_config = _VERBATIM

    role: Literal["user", "assistant"]
    content: NonEmptyStr


class LlmRequest(CoreModel):
    model_config = _VERBATIM

    tier: LlmTier
    purpose: NonEmptyStr
    """Pipeline stage making the call (``router``, ``ir_generation``...); used for tracing."""
    system: str = ""
    messages: tuple[LlmMessage, ...] = Field(min_length=1)
    max_tokens: PositiveInt
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    """Reasoning effort; None leaves the model's default. Sampling parameters are not sent:
    current Claude models reject them."""
    stop: tuple[NonEmptyStr, ...] = ()
    response_schema: dict[str, JsonValue] | None = None
    """JSON Schema the response must satisfy (structured output), e.g. QueryIR's."""


class LlmUsage(CoreModel):
    input_tokens: NonNegativeInt
    output_tokens: NonNegativeInt
    cache_read_tokens: NonNegativeInt = 0
    cache_write_tokens: NonNegativeInt = 0


class LlmResponse(CoreModel):
    model_config = _VERBATIM

    text: str
    model: NonEmptyStr
    """The model ID that actually answered."""
    usage: LlmUsage
    stop_reason: NonEmptyStr


@runtime_checkable
class LlmClient(Protocol):
    async def complete(self, request: LlmRequest) -> LlmResponse: ...
