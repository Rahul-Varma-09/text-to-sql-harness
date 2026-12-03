"""T3: the Qdrant vector store, built exactly as the app builds it (entry point +
.env.integration), against the shared VectorStore contract, hybrid and dense-only.
Needs `make infra-up`; the first run downloads the embedding models into the cache dir."""

from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from adapter_vector_qdrant import QdrantVectorStore
from app.vectors import build_vectors
from harness.config import Settings, load_settings
from harness.core import VectorDocument, VectorStore
from testkit.contracts import VectorStoreContract

pytestmark = pytest.mark.qdrant

REPO_ROOT = Path(__file__).resolve().parents[3]


def _settings(**overrides: str) -> Settings:
    return load_settings(REPO_ROOT / ".env.integration", environ=overrides)


async def _cleanup(store: QdrantVectorStore, client_prefix: str) -> None:
    client = store._client
    for collection in (await client.get_collections()).collections:
        if collection.name.startswith(f"{client_prefix}contract_"):
            await client.delete_collection(collection.name)


@pytest.fixture(params=["hybrid", "dense"])
async def qdrant(request: pytest.FixtureRequest) -> AsyncIterator[VectorStore]:
    settings = _settings(VECTOR_HYBRID=str(request.param == "hybrid").lower())
    store = build_vectors(settings)
    assert isinstance(store, QdrantVectorStore)
    yield store
    await _cleanup(store, settings.stores.vector_collection_prefix)
    await store.close()


class TestQdrantContract(VectorStoreContract):
    @pytest.fixture
    def store(self, qdrant: VectorStore) -> VectorStore:
        return qdrant


async def test_meaning_and_exact_words_both_count(qdrant: VectorStore) -> None:
    """Dense finds a paraphrase; in hybrid mode an exact code still ranks first."""
    collection = "contract_meaning"
    await qdrant.upsert(
        collection,
        [
            VectorDocument(id="ship", text="shipments: parcels moved to customers by carriers"),
            VectorDocument(id="veh", text="vehicles: trucks and vans in the fleet"),
            VectorDocument(id="code", text="fulfilment centre FC-BLR-07 daily throughput"),
        ],
    )
    assert (await qdrant.search(collection, "deliveries", top_k=1))[0].id == "ship"
    assert (await qdrant.search(collection, "FC-BLR-07", top_k=1))[0].id == "code"


async def test_ids_page_through_large_collections(qdrant: VectorStore) -> None:
    collection = "contract_paging"
    docs = [VectorDocument(id=f"d{i}", text=f"document number {i}") for i in range(300)]
    await qdrant.upsert(collection, docs)
    assert await qdrant.ids(collection) == {d.id for d in docs}
