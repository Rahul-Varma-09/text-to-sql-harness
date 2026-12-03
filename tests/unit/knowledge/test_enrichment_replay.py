"""Enrichment through the real LLM factory on replayed responses (``LLM_MODE=replay`` from
.env.test; ``make record`` re-records against the live model). Asserts only what any good
answer satisfies, so a fresh recording keeps the test green."""

from datetime import UTC, datetime, timedelta

from app.llm import build_llm
from harness.config import Settings
from harness.core import (
    ArtifactStatus,
    CatalogSource,
    FakeClock,
    InMemoryCatalogStore,
    InMemorySourceAdapter,
    InMemoryUsageSink,
)
from harness.knowledge import ColumnGroupStage, EnrichmentStage, IngestionService, ProfileStage
from harness.knowledge.enrichment import GROUP_CHOICES, UPDATED_BY
from harness.observability import Tracer
from testkit.seed import fake_tables
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)
TABLES = ("silver.sz_region", "silver.sz_performance_categories", "silver.sz_vehicle_type")
SEED = fake_tables(TABLES)  # generated once, outside the timeout


async def enrich(
    settings: Settings,
) -> tuple[IngestionService, InMemoryCatalogStore, InMemoryUsageSink, FakeClock]:
    clock = FakeClock(NOW)
    usage = InMemoryUsageSink()
    llm = build_llm(settings, usage_sink=usage, clock=clock, tracer=Tracer("llm"))
    catalog = InMemoryCatalogStore()
    await catalog.upsert_source(
        CatalogSource(
            source_id="s", engine="memory", display_name="S", created_at=NOW, updated_at=NOW
        )
    )
    ingest = settings.ingest
    service = IngestionService(
        {"s": source_settings()},
        catalog,
        lambda sid, _: InMemorySourceAdapter(sid, SEED, clock=clock),
        clock,
        stages=[
            ProfileStage(ingest.sample_rows),
            ColumnGroupStage(
                status_max_distinct=ingest.status_max_distinct,
                min_confidence=ingest.group_min_confidence,
            ),
        ],
        source_stages=[
            EnrichmentStage(
                llm,
                batch_columns=ingest.enrich_batch_columns,
                sample_values=ingest.enrich_sample_values,
                max_tokens=ingest.enrich_max_tokens,
            )
        ],
        stale_after_s=60,
    )
    return service, catalog, usage, clock


async def test_replayed_enrichment_of_seed_tables(llm_settings: Settings) -> None:
    service, catalog, usage, clock = await enrich(llm_settings)
    first = await service.run("s")
    assert first.run.stats["llm_calls"] == 1  # three small tables, one batch
    assert first.run.stats.get("enrich_failed", 0) == 0
    assert len(usage.records) == 1

    described = {
        a.subject: str(a.payload["text"])
        for a in await catalog.list_artifacts("s", kind="description")
    }
    expected = set(TABLES) | {f"{t.namespace}.{t.name}.{c}" for t in SEED for c, _ in t.columns}
    assert set(described) == expected
    assert all(text.strip() for text in described.values())

    for group in await catalog.list_artifacts("s", kind="column_group"):
        assert group.payload["group"] in GROUP_CHOICES
        if group.updated_by == UPDATED_BY:
            assert group.status is ArtifactStatus.PROPOSED

    clock.advance(timedelta(minutes=1))
    second = await service.run("s", force=True)
    assert second.run.stats["llm_calls"] == 0  # hash unchanged: no call, no replay needed
