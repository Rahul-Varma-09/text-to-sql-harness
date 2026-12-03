"""Cube on the integration stack: the generated model written where Cube reads it."""

from datetime import UTC, datetime
from pathlib import Path

from app.sources import source_adapter_factory
from harness.config import Settings
from harness.core import CatalogSource, CatalogStore, InMemoryCatalogStore, SystemClock
from harness.knowledge import IngestionService
from harness.semantic import CubeModelWriter, YamlSemanticStore

REPO = Path(__file__).resolve().parents[1]


async def seed_catalog(
    settings: Settings, source_id: str = "dw_ch", catalog: CatalogStore | None = None
) -> CatalogStore:
    """The seed's catalog as one ingestion run (introspection only) leaves it, in ``catalog``
    (a new in-memory one by default)."""
    catalog = catalog or InMemoryCatalogStore()
    clock = SystemClock()
    now = datetime.now(UTC)
    await catalog.upsert_source(
        CatalogSource(
            source_id=source_id,
            engine="clickhouse",
            display_name="Warehouse",
            created_at=now,
            updated_at=now,
        )
    )
    await IngestionService(
        settings.sources,
        catalog,
        source_adapter_factory(settings, clock),
        clock,
        stages=[],
        stale_after_s=settings.celery.task_time_limit_s,
    ).run(source_id)
    return catalog


async def write_starter_model(settings: Settings) -> None:
    """Generate the starter semantic model into CUBE_MODEL_DIR; Cube recompiles on change."""
    store = YamlSemanticStore(REPO / "semantic" / "model")
    writer = CubeModelWriter(store, await seed_catalog(settings), REPO / settings.cube.model_dir)
    result = await writer.write()
    if result.skipped:
        raise AssertionError(f"Cube model left out entities: {result.skipped}")
