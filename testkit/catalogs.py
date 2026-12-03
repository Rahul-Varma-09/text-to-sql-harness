"""Catalogs for tests: what ingestion would know about some of the seed's tables."""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from harness.core import (
    CatalogSource,
    FakeClock,
    FakeTable,
    InMemoryCatalogStore,
    InMemorySourceAdapter,
)
from harness.knowledge import IngestionService, ProfileStage, RelationshipStage
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)


async def ingested_catalog(
    tables: Sequence[FakeTable], source_id: str = "dw_ch", *, engine: str = "memory"
) -> InMemoryCatalogStore:
    """A catalog with ``tables`` ingested: objects, profiles and inferred relationships."""
    catalog = InMemoryCatalogStore()
    clock = FakeClock(NOW)
    await catalog.upsert_source(
        CatalogSource(
            source_id=source_id,
            engine=engine,
            display_name=source_id,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    await IngestionService(
        {source_id: source_settings()},
        catalog,
        lambda sid, _: InMemorySourceAdapter(sid, tables, clock=clock),
        clock,
        stages=[ProfileStage(200)],
        source_stages=[
            RelationshipStage(
                overlap_sample_rows=1000,
                min_overlap=0.9,
                min_confidence=0.5,
                query_log_lookback=timedelta(days=30),
                query_log_limit=10,
            )
        ],
        stale_after_s=60,
    ).run(source_id)
    return catalog
