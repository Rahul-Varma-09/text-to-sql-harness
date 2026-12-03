"""T3: ingestion end to end on the real engines: the ClickHouse seed as the source and the
Postgres store as the catalog. Run twice: the second run, with no schema change, processes
nothing and makes zero LLM calls (the P1 gate). Needs `make infra-up` and `make infra-seed`."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import clickhouse_connect
import psycopg
import pytest

from adapter_store_postgres import Migrator, PostgresStores
from app.sources import source_adapter_factory
from harness.config import Settings, load_settings
from harness.core import (
    CatalogSource,
    CompiledQuery,
    ObjectRef,
    Principal,
    PrincipalKind,
    Role,
    RunStatus,
    SystemClock,
)
from harness.knowledge import (
    ColumnGroupStage,
    IngestionService,
    ProfileStage,
    RelationshipStage,
)
from testkit.seed import TABLES, VIEWS, alias_joins, load_infra_env, relationships

pytestmark = [pytest.mark.clickhouse, pytest.mark.postgres]

REPO_ROOT = Path(__file__).resolve().parents[3]
INFRA = load_infra_env()


def _dsn(database: str) -> str:
    return (
        f"postgresql://{INFRA.pg_admin_user}:{INFRA.pg_admin_password}"
        f"@{INFRA.host}:{INFRA.pg_port}/{database}"
    )


@pytest.fixture
def database() -> Iterator[str]:
    name = f"t2s_it_{uuid4().hex[:10]}"
    with psycopg.connect(_dsn("postgres"), autocommit=True) as conn:
        conn.execute(f'CREATE DATABASE "{name}"')
    asyncio.run(Migrator(_dsn(name)).up())
    try:
        yield _dsn(name)
    finally:
        with psycopg.connect(_dsn("postgres"), autocommit=True) as conn:
            conn.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


@pytest.fixture
async def stores(database: str) -> AsyncIterator[PostgresStores]:
    bundle = PostgresStores(database, 4)
    await bundle.open()
    yield bundle
    await bundle.close()


SETTINGS = load_settings(REPO_ROOT / ".env.integration", environ={})


async def _service(stores: PostgresStores, settings: Settings = SETTINGS) -> IngestionService:
    clock = SystemClock()
    now = datetime.now(UTC)
    await stores.catalog.upsert_source(
        CatalogSource(
            source_id="dw_ch",
            engine="clickhouse",
            display_name="Warehouse",
            created_at=now,
            updated_at=now,
        )
    )
    ingest = settings.ingest
    return IngestionService(
        {"dw_ch": settings.sources["dw_ch"]},
        stores.catalog,
        source_adapter_factory(settings, clock),
        clock,
        stages=[
            ProfileStage(ingest.sample_rows),
            ColumnGroupStage(
                status_max_distinct=ingest.status_max_distinct,
                min_confidence=ingest.group_min_confidence,
            ),
        ],
        source_stages=[
            RelationshipStage(
                overlap_sample_rows=ingest.overlap_sample_rows,
                min_overlap=ingest.overlap_min_ratio,
                min_confidence=ingest.relationship_min_confidence,
                query_log_lookback=timedelta(days=ingest.query_log_lookback_days),
                query_log_limit=ingest.query_log_limit,
            )
        ],
        exclude=ingest.exclude_tables,
        stale_after_s=settings.celery.task_time_limit_s,
    )


TEST_COPIES = {t.qualified for t in TABLES if t.name.endswith(("_test", "_temp"))}
"""The seed's test and temp copies (sz_items_test, sz_trip_temp, ...): INGEST_EXCLUDE_TABLES
keeps them out."""
OBJECTS = len(TABLES) + len(VIEWS) - len(TEST_COPIES)  # 129 tables + 5 MVs - 14 copies
VIEW_NAMES = {f"{v.database}.{v.name}" for v in VIEWS}


async def test_second_run_without_schema_change_does_nothing(stores: PostgresStores) -> None:
    service = await _service(stores)

    first = await service.run("dw_ch")
    assert first.run.status is RunStatus.SUCCEEDED
    assert len(first.new) == OBJECTS == 120
    assert first.run.stats["excluded"] == len(TEST_COPIES) == 14  # 4 test, 10 temp
    assert not set(first.new) & TEST_COPIES
    # two exported views declare non-Nullable columns their targets hold as Nullable, so
    # reading them fails once the target has NULLs: counted, logged, the run goes on
    assert first.run.stats["profile_failed"] == 2
    assert first.run.stats["profiled"] == OBJECTS - 2

    attendance = await stores.catalog.get_object(
        "dw_ch", ObjectRef(namespace="bronze", name="bz_biomax_employee_daily_attendance")
    )
    assert attendance is not None
    assert attendance.object.partition_key == ("toYYYYMM(log_date)",)
    summary = await stores.catalog.get_object(
        "dw_ch", ObjectRef(namespace="silver", name="order_summary")
    )
    assert summary is not None
    profiles = {
        p.profile.column: p.profile for p in await stores.catalog.get_profiles(summary.object_id)
    }
    assert profiles["order_status"].distinct_estimate == 4

    groups = {
        a.subject: a.payload["group"]
        for a in await stores.catalog.list_artifacts("dw_ch", kind="column_group")
    }
    assert {
        "silver.order_summary.order_id": "id",
        "silver.order_summary.customer_id": "id",  # Int64
        "silver.order_summary.order_status": "status",  # String, 4 distinct in the profile
        "silver.order_summary.created_by": "audit",
        "silver.order_summary.crm_loaded_at": "audit",  # a system-prefixed load time
        "silver.order_summary.order_date": "datetime",  # Date
        "silver.order_summary.total_amount": "money",  # Decimal(12, 2)
        "silver.sz_trip.fc_code": "id",  # Nullable(String) business key
        "silver.customer_master.is_active": "status",  # UInt8
        "silver.sz_trip.is_vehicle_mapped_via_web": "status",  # Nullable(Bool)
        "silver.customer_master.email": "attribute",
        "silver.customer_master.city": "attribute",
        "silver.customer_master.total_orders": "measure",  # a count, not money
        "silver.sz_trip.group_crates_count": "measure",
        "bronze.bz_driver.raw_payload": "text",
        "silver.customer_master.phone": "attribute",  # a number kept as text, on purpose
        "bronze.bz_pincode_complexity_mapping.pincode": "id",  # part of that table's key
    }.items() <= groups.items()

    second = await service.run("dw_ch")
    assert second.processed == ()
    assert second.unchanged == OBJECTS
    assert second.run.stats["llm_calls"] == 0
    assert "overlap_checks" not in second.run.stats  # relationships untouched too
    assert second.run.schema_hash == first.run.schema_hash


async def test_relationships_are_inferred_without_declared_keys(stores: PostgresStores) -> None:
    """ClickHouse declares no foreign keys: names, value overlap and the query log must find
    every seed join, and nothing that isn't one. A raw-layer spelling (``fccode``) is found
    only because the query log shows it joined."""
    marker = f"rel_probe_{uuid4().hex[:8]}"
    adapter = source_adapter_factory(SETTINGS, SystemClock())("dw_ch", SETTINGS.sources["dw_ch"])
    await adapter.execute(
        CompiledQuery(
            engine="clickhouse",
            statement=(
                f"SELECT count() AS {marker} FROM silver.sz_boxes AS b "  # noqa: S608 - marker
                "JOIN silver.sz_fc_master AS f ON f.fc_code = b.fccode"
            ),
        ),
        Principal(
            subject_id="it",
            kind=PrincipalKind.USER,
            display_name="IT",
            roles=frozenset({Role.VIEWER}),
            db_role="harness_ro",
        ),
        max_rows=10,
        timeout_s=10,
    )
    admin = await clickhouse_connect.get_async_client(
        host=INFRA.host,
        port=INFRA.ch_http_port,
        username=INFRA.ch_admin_user,
        password=INFRA.ch_admin_password,
    )
    await admin.command("SYSTEM FLUSH LOGS")
    await admin.close()

    run = await (await _service(stores)).run("dw_ch")
    statements = run.run.stats["query_log_statements"]
    assert isinstance(statements, int)
    assert statements >= 1
    found = {
        a.subject: a for a in await stores.catalog.list_artifacts("dw_ch", kind="relationship")
    }

    def catalogued(subject: str) -> bool:  # neither end is an excluded test copy
        return not any(side.rsplit(".", 1)[0] in TEST_COPIES for side in subject.split("->"))

    truth = {r.subject for r in relationships() if catalogued(r.subject)}
    raw = {r.subject for r in alias_joins() if catalogued(r.subject)}
    assert truth <= set(found)  # recall 1.0 on the tables
    # precision: anything else is a materialized view's key column (the view reads its
    # target table, so the join is real) or a raw-layer join the query log revealed
    extra = set(found) - truth
    assert all(s.split("->")[0].rsplit(".", 1)[0] in VIEW_NAMES or s in raw for s in extra), (
        extra - raw
    )
    probe = "silver.sz_boxes.fccode->silver.sz_fc_master.fc_code"
    assert probe in found
    minimum = SETTINGS.ingest.relationship_min_confidence
    assert all((a.confidence or 0.0) >= minimum for a in found.values())

    (revision,) = await stores.catalog.artifact_history(found[probe].artifact_id)
    # a raw-layer spelling: its name matches the key too (fccode is fc_code in another style)
    assert {e.kind for e in revision.evidence} == {"name_match", "query_log_join", "value_overlap"}
    joined = found["silver.sz_trip.fc_code->silver.sz_fc_master.fc_code"]
    assert joined.payload["cardinality"] == "many_to_one"
    # the excluded test and temp copies take part in no join (preferring a real table over
    # its working copies is covered in tests/unit/knowledge/test_relationships.py)
    assert not [s for s in found if not catalogued(s)]
