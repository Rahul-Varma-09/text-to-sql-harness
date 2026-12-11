"""VectorStore port: card and value search (Qdrant adapter in P2.8). The adapter embeds text."""

from collections.abc import Mapping, Sequence
from typing import Protocol, runtime_checkable

from pydantic import Field, PositiveInt

from harness.core._base import CoreModel, NonEmptyStr, Scalar

VECTORS_ENTRY_POINT_GROUP = "t2s.vectors"
"""Entry-point group of vector store factories, selected by VECTOR_ADAPTER."""


class VectorDocument(CoreModel):
    id: NonEmptyStr
    text: NonEmptyStr
    metadata: dict[str, Scalar] = Field(default_factory=dict)


class SearchHit(CoreModel):
    id: NonEmptyStr
    score: float
    text: str
    metadata: dict[str, Scalar] = Field(default_factory=dict)


@runtime_checkable
class VectorStore(Protocol):
    async def upsert(self, collection: str, documents: Sequence[VectorDocument]) -> None: ...

    async def ping(self) -> str:
        """One round trip to the store (the Infra page). Returns what answered, e.g. the
        server version. Raises when the store can't be reached."""
        ...

    async def delete(self, collection: str, ids: Sequence[str]) -> None: ...

    async def ids(self, collection: str) -> frozenset[str]:
        """Every document id in the collection (empty when it doesn't exist): what an index
        rebuild compares against to delete stale documents."""
        ...

    async def search(
        self,
        collection: str,
        query: str,
        top_k: PositiveInt,
        filters: Mapping[str, Scalar] | None = None,
    ) -> Sequence[SearchHit]:
        """Best ``top_k`` hits, highest score first; ``filters`` match metadata exactly."""
        ...
