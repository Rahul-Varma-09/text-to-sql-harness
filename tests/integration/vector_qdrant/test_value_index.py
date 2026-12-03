"""T3: the value index on the real engines. The ClickHouse seed is profiled (as ingestion does),
its low-cardinality values are indexed in Qdrant with the configured embeddings, and "Pune"
resolves to the right column among the dozens that hold city names. A second rebuild embeds
nothing. Needs `make infra-up` and `make infra-seed`."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from adapter_vector_qdrant import QdrantVectorStore
from app.sources import source_adapter_factory
from app.vectors import build_vectors
from harness.config import load_settings
from harness.core import CatalogSource, InMemoryCatalogStore, SystemClock
from harness.knowledge import IngestionService, ProfileStage, ValueIndex
from harness.semantic import YamlSemanticStore, dimension_columns

pytestmark = [pytest.mark.qdrant, pytest.mark.clickhouse]

REPO_ROOT = Path(__file__).resolve().parents[3]
SETTINGS = load_settings(REPO_ROOT / ".env.integration", environ={})


@pytest.fixture
async def catalog() -> InMemoryCatalogStore:
    """The seed's catalog with profiles, as one ingestion run leaves it."""
    store = InMemoryCatalogStore()
    clock = SystemClock()
    now = datetime.now(UTC)
    await store.upsert_source(
        CatalogSource(
            source_id="dw_ch",
            engine="clickhouse",
            display_name="Warehouse",
            created_at=now,
            updated_at=now,
        )
    )
    service = IngestionService(
        SETTINGS.sources,
        store,
        source_adapter_factory(SETTINGS, clock),
        clock,
        stages=[ProfileStage(SETTINGS.ingest.sample_rows)],
        stale_after_s=SETTINGS.celery.task_time_limit_s,
    )
    await service.run("dw_ch")
    return store


@pytest.fixture
async def index(catalog: InMemoryCatalogStore) -> AsyncIterator[ValueIndex]:
    vectors = build_vectors(SETTINGS)
    assert isinstance(vectors, QdrantVectorStore)
    collection = f"values_{uuid4().hex[:10]}"
    yield ValueIndex(
        catalog,
        vectors,
        max_distinct=SETTINGS.ingest.value_max_distinct,
        collection=collection,
    )
    await vectors._client.delete_collection(
        f"{SETTINGS.stores.vector_collection_prefix}{collection}"
    )
    await vectors.close()


async def test_pune_resolves_on_the_seed(index: ValueIndex) -> None:
    model = await YamlSemanticStore(REPO_ROOT / "semantic" / "model").load()
    dimensions = dimension_columns(model)
    built = await index.rebuild(dimensions)
    assert built.columns > 50
    assert built.embedded == built.values
    print(f"indexed {built.values} values from {built.columns} columns")

    best = (await index.resolve("Pune", top_k=1))[0]
    assert (best.value, best.exact) == ("Pune", True)
    assert best.dimension.endswith("city")  # a modelled city column first

    for entity, dimension in [
        ("vehicles", "vehicles.city"),
        ("shipments", "shipments.customer_city"),
        ("customers", "customers.city"),
        ("fulfilment_centres", "fulfilment_centres.city"),
    ]:
        (match,) = await index.resolve(f"{entity} in Pune", entities={entity}, top_k=1)
        assert (match.value, match.dimension) == ("Pune", dimension), entity

    lowercase = (await index.resolve("trips from pune last week", top_k=1))[0]
    assert (lowercase.value, lowercase.exact) == ("Pune", True)

    again = await index.rebuild(dimensions)
    assert (again.embedded, again.removed, again.values) == (0, 0, built.values)
