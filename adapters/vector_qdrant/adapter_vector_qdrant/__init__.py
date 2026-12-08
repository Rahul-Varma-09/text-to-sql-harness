"""VectorStore on Qdrant with local FastEmbed embeddings, dense or hybrid (dense + BM25).
Selected by ``VECTOR_ADAPTER=qdrant`` through the ``t2s.vectors`` entry point."""

from qdrant_client import AsyncQdrantClient

from adapter_vector_qdrant.store import DENSE, SPARSE, Embedder, QdrantVectorStore, point_id
from harness.config import Settings


def qdrant_vectors(settings: Settings) -> QdrantVectorStore:
    """Entry point for ``VECTOR_ADAPTER=qdrant``."""
    stores = settings.stores
    if stores.vector_url is None:
        raise ValueError("VECTOR_ADAPTER=qdrant needs VECTOR_URL")
    return QdrantVectorStore(
        AsyncQdrantClient(url=stores.vector_url, timeout=stores.vector_timeout_s),
        Embedder(
            dense_model=stores.vector_dense_model,
            sparse_model=stores.vector_sparse_model if stores.vector_hybrid else None,
            cache_dir=stores.vector_model_cache_dir,
        ),
        prefix=stores.vector_collection_prefix,
        hybrid=stores.vector_hybrid,
    )


__all__ = ["DENSE", "SPARSE", "Embedder", "QdrantVectorStore", "point_id", "qdrant_vectors"]
