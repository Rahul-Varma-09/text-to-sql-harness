# adapter_vector_qdrant

`VectorStore` on Qdrant, embedding on this machine with FastEmbed. Selected by
`VECTOR_ADAPTER=qdrant` through the `t2s.vectors` entry point.

| Setting | Meaning |
| --- | --- |
| `VECTOR_URL` | Qdrant's HTTP URL |
| `VECTOR_COLLECTION_PREFIX` | Prepended to every collection name |
| `VECTOR_HYBRID` | `true`: dense + BM25 sparse vectors, fused by reciprocal rank; `false`: dense only |
| `VECTOR_DENSE_MODEL` | FastEmbed dense model, e.g. `BAAI/bge-small-en-v1.5` (384 dimensions) |
| `VECTOR_SPARSE_MODEL` | FastEmbed sparse model for hybrid search, e.g. `Qdrant/bm25` (Qdrant applies IDF) |
| `VECTOR_MODEL_CACHE_DIR` | Where the models are downloaded once and read from afterwards |
| `VECTOR_TIMEOUT_S` | Seconds one call to Qdrant may take before it fails (raise it on a busy machine) |

- Collections are created on first upsert (cosine distance; dense size from the model).
- Point ids are UUID5s of the document ids; the document id, text and metadata are the payload,
  and filters match `metadata.<key>` exactly.
- Embedding runs in a worker thread; models load on first use.
- A search on a collection that doesn't exist returns nothing.

The shared `VectorStoreContract` runs against it in T3 (`tests/integration/vector_qdrant`).
