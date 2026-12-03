"""Shared fixtures. Tier markers, timeouts and budgets come from ``testkit.pytest_tiers``."""

from collections.abc import Iterator
from pathlib import Path

import pytest  # once, rather than inside the first test's 1 s timeout
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import adapter_llm  # noqa: F401 - the app container loads the LLM SDK (~1 s): import it here,
from harness.config import Settings, load_settings, recording_environ
from harness.observability import Telemetry, configure_tracing

pytest_plugins = ["testkit.pytest_tiers", "pytester"]

REPO_ROOT = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------------ shared fixtures


@pytest.fixture
def settings() -> Settings:
    """Settings from .env.test, ignoring the developer's shell environment."""
    return load_settings(REPO_ROOT / ".env.test", environ={})


@pytest.fixture
def llm_settings() -> Settings:
    """.env.test plus LLM_MODE and LLM_API_KEY from the shell, so tests that call the LLM
    replay by default and re-record under ``make record``."""
    return load_settings(REPO_ROOT / ".env.test", environ=recording_environ())


@pytest.fixture
def spans() -> InMemorySpanExporter:
    """Finished spans, for asserting on tracing."""
    return InMemorySpanExporter()


@pytest.fixture
def telemetry(settings: Settings, spans: InMemorySpanExporter) -> Iterator[Telemetry]:
    """A tracer provider built from .env.test that exports into ``spans``."""
    telemetry = configure_tracing(
        settings.observability, settings.app, extra_processors=[SimpleSpanProcessor(spans)]
    )
    yield telemetry
    telemetry.shutdown()
