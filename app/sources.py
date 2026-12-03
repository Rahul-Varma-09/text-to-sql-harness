"""Source adapters by SOURCE__<ID>__ADAPTER, from the ``t2s.sources`` entry points, so the app
never imports an adapter package. ``memory`` (an empty in-process SQLite source) is built in."""

from collections.abc import Callable
from importlib.metadata import entry_points

from harness.config import Settings, SourceSettings
from harness.core import (
    SOURCES_ENTRY_POINT_GROUP,
    Clock,
    InMemorySourceAdapter,
    SourceAdapter,
)

AdapterEntryPoint = Callable[[str, SourceSettings, Settings, Clock], SourceAdapter]
"""(source_id, its SourceSettings, all Settings, clock) -> adapter."""


class UnknownSourceAdapterError(RuntimeError):
    """SOURCE__<ID>__ADAPTER names an adapter that isn't installed."""


def memory_source(
    source_id: str, source: SourceSettings, settings: Settings, clock: Clock
) -> SourceAdapter:
    """The ``memory`` adapter: an empty, always-reachable source for development and tests."""
    del source, settings
    return InMemorySourceAdapter(source_id, [], clock=clock)


def available_source_adapters() -> list[str]:
    return sorted(ep.name for ep in entry_points(group=SOURCES_ENTRY_POINT_GROUP))


def source_adapter_factory(
    settings: Settings, clock: Clock
) -> Callable[[str, SourceSettings], SourceAdapter]:
    """The registry's factory: resolves the adapter named in each source's settings."""

    def build(source_id: str, source: SourceSettings) -> SourceAdapter:
        matches = entry_points(group=SOURCES_ENTRY_POINT_GROUP, name=source.adapter)
        if not matches:
            installed = ", ".join(available_source_adapters()) or "none"
            raise UnknownSourceAdapterError(
                f"SOURCE__{source_id.upper()}__ADAPTER={source.adapter} is not installed "
                f"(available: {installed})"
            )
        factory: AdapterEntryPoint = next(iter(matches)).load()
        return factory(source_id, source, settings, clock)

    return build
