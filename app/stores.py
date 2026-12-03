"""Selects the store bundle by META_DB_ADAPTER from the ``t2s.stores`` entry points, so the
app never imports an adapter package: installing one makes it available."""

from collections.abc import Callable
from importlib.metadata import entry_points

from harness.config import Settings
from harness.core import STORES_ENTRY_POINT_GROUP, InMemoryStores, StoreBundle

StoreFactory = Callable[[Settings], StoreBundle]


class UnknownStoreAdapterError(RuntimeError):
    """META_DB_ADAPTER names an adapter that isn't installed."""


def memory_stores(settings: Settings) -> StoreBundle:
    """The ``memory`` adapter: in-process fakes, lost on restart."""
    del settings
    return InMemoryStores()


def available_store_adapters() -> list[str]:
    return sorted(ep.name for ep in entry_points(group=STORES_ENTRY_POINT_GROUP))


def build_stores(settings: Settings) -> StoreBundle:
    name = settings.stores.meta_db_adapter
    matches = entry_points(group=STORES_ENTRY_POINT_GROUP, name=name)
    if not matches:
        installed = ", ".join(available_store_adapters()) or "none"
        raise UnknownStoreAdapterError(
            f"META_DB_ADAPTER={name} is not installed (available: {installed})"
        )
    factory: StoreFactory = next(iter(matches)).load()
    return factory(settings)
