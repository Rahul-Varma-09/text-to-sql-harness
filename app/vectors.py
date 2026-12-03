"""Selects the vector store by VECTOR_ADAPTER from the ``t2s.vectors`` entry points, so the
app never imports an adapter package: installing one makes it available."""

from collections.abc import Callable
from importlib.metadata import entry_points

from harness.config import Settings
from harness.core import VECTORS_ENTRY_POINT_GROUP, InMemoryVectorStore, VectorStore

VectorFactory = Callable[[Settings], VectorStore]


class UnknownVectorAdapterError(RuntimeError):
    """VECTOR_ADAPTER names an adapter that isn't installed."""


def memory_vectors(settings: Settings) -> VectorStore:
    """The ``memory`` adapter: word-overlap search in process, lost on restart."""
    del settings
    return InMemoryVectorStore()


def available_vector_adapters() -> list[str]:
    return sorted(ep.name for ep in entry_points(group=VECTORS_ENTRY_POINT_GROUP))


def build_vectors(settings: Settings) -> VectorStore:
    name = settings.stores.vector_adapter
    matches = entry_points(group=VECTORS_ENTRY_POINT_GROUP, name=name)
    if not matches:
        installed = ", ".join(available_vector_adapters()) or "none"
        raise UnknownVectorAdapterError(
            f"VECTOR_ADAPTER={name} is not installed (available: {installed})"
        )
    factory: VectorFactory = next(iter(matches)).load()
    return factory(settings)
