"""T3 (P1.4): the Postgres adapter on the seed's modelled tables mirrored into Postgres, built
exactly as the app builds it (entry point + .env.integration). Needs `make infra-up` and
`make infra-seed`."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from pydantic import SecretStr

from app.sources import source_adapter_factory
from harness.config import Settings, load_settings
from harness.core import (
    AccessDeniedError,
    CompiledQuery,
    FakeClock,
    ForeignKey,
    ObjectKind,
    ObjectRef,
    Principal,
    PrincipalKind,
    QueryFailedError,
    QueryLimitExceededError,
    Role,
    SourceAdapter,
)
from testkit.contracts import SourceAdapterContract
from testkit.seed import TABLES_BY_NAME, generate, load_infra_env
from testkit.seed.generate import CITIES
from testkit.seed.load import PG_TABLES

pytestmark = pytest.mark.postgres

REPO_ROOT = Path(__file__).resolve().parents[3]
INFRA = load_infra_env()
NOW = datetime(2026, 12, 1, tzinfo=UTC)
PRINCIPAL = Principal(
    subject_id="it",
    kind=PrincipalKind.USER,
    display_name="IT",
    roles=frozenset({Role.VIEWER}),
    db_role="harness_ro",
)
TRIP = ObjectRef(namespace="silver", name="sz_trip")


def _settings() -> Settings:
    return load_settings(REPO_ROOT / ".env.integration", environ={})


def _column(table: str, name: str) -> list[object]:
    index = [c.name for c in TABLES_BY_NAME[table].insertable].index(name)
    return [row[index] for row in generate().tables[table]]


@pytest.fixture
async def postgres() -> AsyncIterator[SourceAdapter]:
    settings = _settings()
    adapter = source_adapter_factory(settings, FakeClock(NOW))("dw_pg", settings.sources["dw_pg"])
    yield adapter
    await adapter.close()  # type: ignore[attr-defined]


class TestPostgresContract(SourceAdapterContract):
    @pytest.fixture
    def adapter(self, postgres: SourceAdapter) -> SourceAdapter:
        return postgres

    @pytest.fixture
    def seeded_ref(self) -> ObjectRef:
        return TRIP

    @pytest.fixture
    def select_query(self) -> CompiledQuery:
        return CompiledQuery(
            engine="postgres",
            statement="SELECT fc_code FROM silver.sz_fc_master "
            "WHERE fc_code IN ('FC00001', 'FC00002') ORDER BY fc_code",
        )

    @pytest.fixture
    def expected_rows(self) -> tuple[tuple[object, ...], ...]:
        return (("FC00001",), ("FC00002",))

    @pytest.fixture
    def write_query(self) -> CompiledQuery:
        return CompiledQuery(
            engine="postgres", statement="INSERT INTO silver.sz_fc_master (fc_code) VALUES ('X')"
        )

    @pytest.fixture
    def principal(self) -> Principal:
        return PRINCIPAL


# ------------------------------------------------------------------ Postgres specifics


async def test_connection_reports_version_and_tables(postgres: SourceAdapter) -> None:
    check = await postgres.test_connection()
    assert check.ok
    assert check.detail.startswith("PostgreSQL 17")
    assert check.detail.endswith(f"{len(PG_TABLES)} tables in silver of t2s_wh")


async def test_introspection_reads_declared_keys(postgres: SourceAdapter) -> None:
    objects = {f"{o.ref.namespace}.{o.ref.name}": o for o in await postgres.introspect()}
    assert set(objects) == set(PG_TABLES)
    trip = objects["silver.sz_trip"]
    assert trip.kind is ObjectKind.TABLE
    assert trip.primary_key == ("trip_id",)
    assert trip.estimated_rows == len(_column("silver.sz_trip", "trip_id"))
    assert set(trip.foreign_keys) == {
        ForeignKey(
            columns=("vehicle_id",),
            references=ObjectRef(namespace="silver", name="sz_vehicle"),
            referenced_columns=("vehicle_id",),
        ),
        ForeignKey(
            columns=("fc_code",),
            references=ObjectRef(namespace="silver", name="sz_fc_master"),
            referenced_columns=("fc_code",),
        ),
    }
    types = {c.name: (c.native_type, c.nullable) for c in trip.columns}
    assert types["trip_id"] == ("text", False)
    assert types["fc_code"] == ("text", True)
    assert objects["silver.sz_items"].primary_key == ("fc_code", "sales_order_id", "id")


async def test_profile_uses_the_seed(postgres: SourceAdapter) -> None:
    profiles = {p.column: p for p in await postgres.profile(TRIP, 1_000)}
    trips = _column("silver.sz_trip", "trip_id")
    assert profiles["trip_id"].sampled_rows == len(trips)
    assert profiles["trip_id"].distinct_estimate == len(set(trips))
    fc_codes = _column("silver.sz_trip", "fc_code")
    assert profiles["fc_code"].distinct_estimate == len(set(fc_codes) - {None})
    assert profiles["fc_code"].null_fraction == pytest.approx(fc_codes.count(None) / len(fc_codes))
    cities = {
        value
        for p in await postgres.profile(ObjectRef(namespace="silver", name="sz_fc_master"), 100)
        if p.column == "city"
        for value, _ in p.top_values
    }
    assert cities <= set(CITIES)


async def test_profile_of_an_unknown_table_fails(postgres: SourceAdapter) -> None:
    with pytest.raises(QueryFailedError):
        await postgres.profile(ObjectRef(namespace="silver", name="no_such_table"), 10)


async def test_value_overlap_follows_a_declared_key(postgres: SourceAdapter) -> None:
    overlap = await postgres.value_overlap(
        TRIP, "fc_code", ObjectRef(namespace="silver", name="sz_fc_master"), "fc_code", 1_000
    )
    assert overlap.child_distinct == len(set(_column("silver.sz_trip", "fc_code")) - {None})
    assert overlap.ratio == 1.0


async def test_the_query_log_shows_what_ran(postgres: SourceAdapter) -> None:
    # pg_stat_statements groups statements by shape (aliases and constants aside), so a
    # marker can't tell this run's statement apart: start from empty statistics instead
    async with await psycopg.AsyncConnection.connect(
        host=INFRA.host,
        port=INFRA.pg_port,
        user=INFRA.pg_admin_user,
        password=INFRA.pg_admin_password,
        dbname=INFRA.pg_warehouse_db,
        autocommit=True,
    ) as admin:
        await admin.execute("SELECT pg_stat_statements_reset()")
    statement = "SELECT count(*) AS trips FROM silver.sz_trip WHERE fc_code = 'FC00003'"
    await postgres.execute(
        CompiledQuery(engine="postgres", statement=statement),
        PRINCIPAL,
        max_rows=10,
        timeout_s=10,
    )
    entries = await postgres.read_query_log(datetime.now(UTC) - timedelta(minutes=5), 10_000)
    ours = [e for e in entries if "FROM silver.sz_trip WHERE fc_code = $1" in e.statement]
    assert len(ours) == 1
    assert ours[0].user == "harness_ro"


async def test_rows_are_cut_at_the_limit(postgres: SourceAdapter) -> None:
    result = await postgres.execute(
        CompiledQuery(engine="postgres", statement="SELECT trip_id FROM silver.sz_trip"),
        PRINCIPAL,
        max_rows=5,
        timeout_s=10,
    )
    assert len(result.rows) == 5
    assert result.truncated
    assert [c.name for c in result.columns] == ["trip_id"]


async def test_slow_queries_are_stopped_by_the_server(postgres: SourceAdapter) -> None:
    with pytest.raises(QueryLimitExceededError):
        await postgres.execute(
            CompiledQuery(engine="postgres", statement="SELECT pg_sleep(5)"),
            PRINCIPAL,
            max_rows=1,
            timeout_s=1,
        )


async def test_explain_estimates_a_scan(postgres: SourceAdapter) -> None:
    result = await postgres.explain(
        CompiledQuery(
            engine="postgres",
            statement="SELECT * FROM silver.sz_trip WHERE vehicle_id = 'VEH00003'",
        ),
        PRINCIPAL,
    )
    assert result.estimated_rows_scanned == len(_column("silver.sz_trip", "trip_id"))
    assert "Seq Scan" in result.plan


async def test_other_database_roles_are_refused(postgres: SourceAdapter) -> None:
    other = PRINCIPAL.model_copy(update={"db_role": "finance_ro"})
    with pytest.raises(AccessDeniedError, match="runs as 'harness_ro'"):
        await postgres.execute(CompiledQuery(engine="postgres", statement="SELECT 1"), other, 1, 5)


async def test_wrong_password_fails_the_connection_test_without_echoing_it() -> None:
    settings = _settings()
    bad = settings.sources["dw_pg"].model_copy(update={"password": SecretStr("Wr0ng-pass")})
    adapter = source_adapter_factory(settings, FakeClock(NOW))("dw_pg", bad)
    check = await adapter.test_connection()
    await adapter.close()  # type: ignore[attr-defined]
    assert not check.ok
    assert "Wr0ng-pass" not in check.detail
