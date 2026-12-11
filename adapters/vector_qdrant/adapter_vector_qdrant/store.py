"""VectorStore on Qdrant, embedding with FastEmbed on this machine.

Each document gets a dense vector (``VECTOR_DENSE_MODEL``, e.g. ``BAAI/bge-small-en-v1.5``) and,
with ``VECTOR_HYBRID``, a sparse BM25 vector (``VECTOR_SPARSE_MODEL``; Qdrant applies IDF).
Hybrid search runs both and fuses the two rankings by reciprocal rank (RRF), so exact words
(codes, names) and meaning ("deliveries" for shipments) both count.

Models download once into ``VECTOR_MODEL_CACHE_DIR`` and are loaded lazily on first use.
Embedding is CPU work, so it runs in a worker thread. Qdrant needs UUID point ids: each
document id maps to a stable UUID5, and the original id travels in the payload.
"""

import asyncio
from collections.abc import Mapping, Sequence
from functools import cached_property
from typing import Any, Final
from uuid import NAMESPACE_URL, uuid5

from fastembed import SparseTextEmbedding, TextEmbedding
from qdrant_client import AsyncQdrantClient, models

from harness.core import Scalar, SearchHit, VectorDocument

DENSE = "dense"
SPARSE = "sparse"
PAGE = 256
_POINT_NAMESPACE = uuid5(NAMESPACE_URL, "t2s-harness/vector-documents")


def point_id(document_id: str) -> str:
    return str(uuid5(_POINT_NAMESPACE, document_id))


def _condition(key: str, value: Scalar) -> models.FieldCondition:
    """Exact match on ``metadata.<key>``; Qdrant matches only str, int and bool exactly, so a
    float matches as the one-point range [value, value]."""
    field = f"metadata.{key}"
    if isinstance(value, float):
        return models.FieldCondition(key=field, range=models.Range(gte=value, lte=value))
    return models.FieldCondition(key=field, match=models.MatchValue(value=value))


class Embedder:
    """FastEmbed models, loaded on first use (loading reads or downloads the model files)."""

    def __init__(self, *, dense_model: str, sparse_model: str | None, cache_dir: str) -> None:
        self._dense_name = dense_model
        self._sparse_name = sparse_model
        self._cache_dir = cache_dir

    @cached_property
    def dense(self) -> TextEmbedding:
        return TextEmbedding(model_name=self._dense_name, cache_dir=self._cache_dir)

    @cached_property
    def sparse(self) -> SparseTextEmbedding | None:
        if self._sparse_name is None:
            return None
        return SparseTextEmbedding(model_name=self._sparse_name, cache_dir=self._cache_dir)

    @cached_property
    def size(self) -> int:
        return len(self.embed_dense(["size probe"])[0])

    def embed_dense(self, texts: Sequence[str]) -> list[list[float]]:
        return [vector.tolist() for vector in self.dense.embed(list(texts))]

    def embed_sparse(self, texts: Sequence[str]) -> list[models.SparseVector]:
        if self.sparse is None:
            return []
        return [
            models.SparseVector(indices=e.indices.tolist(), values=e.values.tolist())
            for e in self.sparse.embed(list(texts))
        ]

    def embed_sparse_query(self, text: str) -> models.SparseVector | None:
        if self.sparse is None:
            return None
        (embedding,) = list(self.sparse.query_embed(text))
        return models.SparseVector(
            indices=embedding.indices.tolist(), values=embedding.values.tolist()
        )


class QdrantVectorStore:
    def __init__(
        self,
        client: AsyncQdrantClient,
        embedder: Embedder,
        *,
        prefix: str,
        hybrid: bool,
    ) -> None:
        self._client = client
        self._embedder = embedder
        self._prefix = prefix
        self._hybrid = hybrid and embedder._sparse_name is not None
        self._ready: set[str] = set()
        self._lock = asyncio.Lock()

    def _name(self, collection: str) -> str:
        return f"{self._prefix}{collection}"

    async def close(self) -> None:
        await self._client.close()

    async def ping(self) -> str:
        info = await self._client.info()
        return f"Qdrant {info.version}"

    async def _exists(self, name: str) -> bool:
        return name in self._ready or await self._client.collection_exists(name)

    async def _ensure(self, name: str) -> None:
        async with self._lock:
            if name in self._ready:
                return
            if not await self._client.collection_exists(name):
                size = await asyncio.to_thread(lambda: self._embedder.size)
                await self._client.create_collection(
                    name,
                    vectors_config={
                        DENSE: models.VectorParams(size=size, distance=models.Distance.COSINE)
                    },
                    sparse_vectors_config=(
                        {SPARSE: models.SparseVectorParams(modifier=models.Modifier.IDF)}
                        if self._hybrid
                        else None
                    ),
                )
            self._ready.add(name)

    async def upsert(self, collection: str, documents: Sequence[VectorDocument]) -> None:
        if not documents:
            return
        name = self._name(collection)
        await self._ensure(name)
        texts = [d.text for d in documents]
        dense = await asyncio.to_thread(self._embedder.embed_dense, texts)
        sparse = await asyncio.to_thread(self._embedder.embed_sparse, texts) if self._hybrid else []
        points = []
        for i, document in enumerate(documents):
            vector: dict[str, Any] = {DENSE: dense[i]}
            if sparse:
                vector[SPARSE] = sparse[i]
            points.append(
                models.PointStruct(
                    id=point_id(document.id),
                    vector=vector,
                    payload={
                        "id": document.id,
                        "text": document.text,
                        "metadata": document.metadata,
                    },
                )
            )
        await self._client.upsert(name, points=points, wait=True)

    async def delete(self, collection: str, ids: Sequence[str]) -> None:
        name = self._name(collection)
        if not ids or not await self._exists(name):
            return
        await self._client.delete(
            name, points_selector=models.PointIdsList(points=[point_id(i) for i in ids]), wait=True
        )

    async def ids(self, collection: str) -> frozenset[str]:
        name = self._name(collection)
        if not await self._exists(name):
            return frozenset()
        found: set[str] = set()
        offset: Any = None
        while True:
            points, offset = await self._client.scroll(
                name, limit=PAGE, offset=offset, with_payload=["id"], with_vectors=False
            )
            found.update(str((p.payload or {}).get("id")) for p in points)
            if offset is None:
                return frozenset(found)

    async def search(
        self,
        collection: str,
        query: str,
        top_k: int,
        filters: Mapping[str, Scalar] | None = None,
    ) -> Sequence[SearchHit]:
        if top_k < 1:
            raise ValueError("top_k must be positive")
        name = self._name(collection)
        if not await self._exists(name):
            return ()
        condition = (
            models.Filter(must=[_condition(key, value) for key, value in filters.items()])
            if filters
            else None
        )
        dense = (await asyncio.to_thread(self._embedder.embed_dense, [query]))[0]
        if not self._hybrid:
            result = await self._client.query_points(
                name,
                query=dense,
                using=DENSE,
                query_filter=condition,
                limit=top_k + TIE_SLACK,
                with_payload=True,
            )
            return _best([(_hit(p), float(p.score)) for p in result.points if p.payload], top_k)
        # Hybrid: dense and keyword lists fused here rather than by Qdrant, so that equal
        # scores (common for keyword matches) rank by id and the same query always gets the
        # same hits; replayed LLM recordings are keyed on the prompt these hits build.
        sparse = await asyncio.to_thread(self._embedder.embed_sparse_query, query)
        depth = max(top_k * 4, 20)
        lists = [
            await self._client.query_points(
                name,
                query=dense,
                using=DENSE,
                query_filter=condition,
                limit=depth,
                with_payload=True,
            )
        ]
        if sparse is not None and sparse.indices:
            lists.append(
                await self._client.query_points(
                    name,
                    query=sparse,
                    using=SPARSE,
                    query_filter=condition,
                    limit=depth,
                    with_payload=True,
                )
            )
        fused: dict[str, float] = {}
        hits: dict[str, SearchHit] = {}
        for result in lists:
            ranked = sorted(
                ((_hit(p), float(p.score)) for p in result.points if p.payload),
                key=lambda pair: (-pair[1], pair[0].id),
            )
            for rank, (hit, _) in enumerate(ranked):
                hits[hit.id] = hit
                fused[hit.id] = fused.get(hit.id, 0.0) + 1 / (rank + RRF_OFFSET)
        return _best(
            [(hits[i].model_copy(update={"score": f}), f) for i, f in fused.items()], top_k
        )


TIE_SLACK: Final = 10
"""Extra hits fetched so that equal scores at the cut-off can be ranked by id."""
RRF_OFFSET: Final = 2
"""Reciprocal rank fusion as Qdrant computes it: 1 / (rank + 2), rank from 0."""


def _hit(point: Any) -> SearchHit:
    payload = point.payload or {}
    return SearchHit(
        id=str(payload.get("id")),
        score=float(point.score),
        text=str(payload.get("text", "")),
        metadata=dict(payload.get("metadata") or {}),
    )


def _best(scored: list[tuple[SearchHit, float]], top_k: int) -> tuple[SearchHit, ...]:
    """The ``top_k`` best by score, equal scores by id: the same every time."""
    ordered = sorted(scored, key=lambda pair: (-pair[1], pair[0].id))
    return tuple(hit for hit, _ in ordered[:top_k])
