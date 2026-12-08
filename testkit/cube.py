"""Cube on the integration stack: the generated model written where Cube reads it.

``write_starter_model(settings, postgres=True)`` adds a test-only entity on the Postgres copy
of the seed (``pg_vehicles`` on ``dw_pg``, P5.3) next to the starter model. It never joins
``semantic/model``: a new entity there would change retrieval, and every recorded replay with
it."""

import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from app.sources import source_adapter_factory
from harness.config import Settings
from harness.core import CatalogSource, CatalogStore, InMemoryCatalogStore, SystemClock
from harness.knowledge import IngestionService
from harness.semantic import CubeModelWriter, YamlSemanticStore

REPO = Path(__file__).resolve().parents[1]
POSTGRES_MODEL = Path(__file__).resolve().parent / "fixtures" / "semantic_postgres"
"""Test-only semantic entities on the Postgres source, one folder per source like the store."""
POSTGRES_SOURCE = "dw_pg"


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
            engine=settings.sources[source_id].adapter,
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


def with_postgres_model(directory: Path) -> Path:
    """The starter model and the test-only Postgres entities, copied into ``directory``."""
    shutil.copytree(REPO / "semantic" / "model", directory)
    shutil.copytree(POSTGRES_MODEL, directory, dirs_exist_ok=True)
    return directory


async def write_starter_model(settings: Settings, *, postgres: bool = False) -> None:
    """Generate the starter semantic model into CUBE_MODEL_DIR; Cube recompiles on change.
    ``postgres``: with the test-only entities on the Postgres source as well."""
    catalog = await seed_catalog(settings)
    with tempfile.TemporaryDirectory() as scratch:
        directory = REPO / "semantic" / "model"
        if postgres:
            directory = with_postgres_model(Path(scratch) / "model")
            await seed_catalog(settings, POSTGRES_SOURCE, catalog)
        writer = CubeModelWriter(
            YamlSemanticStore(directory), catalog, REPO / settings.cube.model_dir
        )
        result = await writer.write()
    if result.skipped:
        raise AssertionError(f"Cube model left out entities: {result.skipped}")
