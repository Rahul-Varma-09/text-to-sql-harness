"""Builds the LlmClient from the ``t2s.llm`` entry point, so the app never imports the LLM
adapter package (which depends on this one). The adapter's factory picks live, record,
replay or fake by LLM_MODE and meters every call into the usage recorder."""

from collections.abc import Callable
from importlib.metadata import entry_points
from typing import Any

from harness.config import Settings
from harness.core import LLM_ENTRY_POINT_GROUP, Clock, LlmClient, UsageSink
from harness.observability import Tracer

LlmFactory = Callable[..., LlmClient]
FACTORY_NAME = "default"


class LlmAdapterMissingError(RuntimeError):
    """No package provides the ``t2s.llm`` entry point."""


def build_llm(
    settings: Settings, *, usage_sink: UsageSink, clock: Clock, tracer: Tracer, **extra: Any
) -> LlmClient:
    matches = entry_points(group=LLM_ENTRY_POINT_GROUP, name=FACTORY_NAME)
    if not matches:
        raise LlmAdapterMissingError(
            f"no '{FACTORY_NAME}' entry point in group {LLM_ENTRY_POINT_GROUP}: "
            "install t2s-adapter-llm"
        )
    factory: LlmFactory = next(iter(matches)).load()
    return factory(settings.llm, usage_sink=usage_sink, clock=clock, tracer=tracer, **extra)
