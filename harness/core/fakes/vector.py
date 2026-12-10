"""In-memory VectorStore. Scores by word overlap (cosine over word sets) instead of embeddings."""

import math
import re
from collections.abc import Mapping, Sequence

from harness.core._base import Scalar
from harness.core.ports.vector import SearchHit, VectorDocument

_WORD = re.compile(r"[a-z0-9]+")


def _words(text: str) -> set[str]:
    return set(_WORD.findall(text.lower()))


class InMemoryVectorStore:
    def __init__(self) -> None:
        self._collections: dict[str, dict[str, VectorDocument]] = {}

    async def ping(self) -> str:
        return "in memory (lost on restart)"

    async def upsert(self, collection: str, documents: Sequence[VectorDocument]) -> None:
        docs = self._collections.setdefault(collection, {})
        for document in documents:
            docs[document.id] = document

    async def delete(self, collection: str, ids: Sequence[str]) -> None:
        docs = self._collections.get(collection, {})
        for doc_id in ids:
            docs.pop(doc_id, None)

    async def ids(self, collection: str) -> frozenset[str]:
        return frozenset(self._collections.get(collection, {}))

    async def search(
        self,
        collection: str,
        query: str,
        top_k: int,
        filters: Mapping[str, Scalar] | None = None,
    ) -> Sequence[SearchHit]:
        if top_k < 1:
            raise ValueError("top_k must be positive")
        wanted = _words(query)
        scored: list[tuple[float, VectorDocument]] = []
        for doc in self._collections.get(collection, {}).values():
            if filters and any(doc.metadata.get(k) != v for k, v in filters.items()):
                continue
            have = _words(doc.text)
            score = (
                len(wanted & have) / math.sqrt(len(wanted) * len(have)) if wanted and have else 0.0
            )
            scored.append((score, doc))
        scored.sort(key=lambda pair: (-pair[0], pair[1].id))
        return tuple(
            SearchHit(id=doc.id, score=score, text=doc.text, metadata=doc.metadata)
            for score, doc in scored[:top_k]
        )
