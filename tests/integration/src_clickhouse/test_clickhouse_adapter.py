"""T3: the ClickHouse adapter on the seed data, built exactly as the app builds it (entry
point + .env.integration). Needs `make infra-up` and `make infra-seed`."""

import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import clickhouse_connect
import pytest

from app.sources import source_adapter_factory
from harness.config import Settings, load_settings
from harness.core import (
    AccessDeniedError,
    CompiledQuery,
    FakeClock,
    ObjectKind,
    ObjectRef,
    Principal,
    PrincipalKind,
    QueryLimitExceededError,
    Role,
    SourceAdapter,
)
from testkit.contracts import SourceAdapterContract
from testkit.seed import TABLES, TABLES_BY_NAME, VIEWS, generate, load_infra_env
from testkit.seed.generate import CITIES

pytestmark = pytest.mark.clickhouse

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


def _settings() -> Settings:
    return load_settings(REPO_ROOT / ".env.integration", environ={})


@pytest.fixture
async def clickhouse() -> AsyncIterator[SourceAdapter]:
    settings = _settings()
    adapter = source_adapter_factory(settings, FakeClock(NOW))("dw_ch", settings.sources["dw_ch"])
    yield adapter
    await adapter.close()  # type: ignore[attr-defined]


class TestClickHouseContract(SourceAdapterContract):
    @pytest.fixture
    def adapter(self, clickhouse: SourceAdapter) -> SourceAdapter:
        return clickhouse

    @pytest.fixture
    def seeded_ref(self) -> ObjectRef:
        return ObjectRef(namespace="silver", name="sz_trip")

    @pytest.fixture
    def select_query(self) -> CompiledQuery:
        return CompiledQuery(
            engine="clickhouse",
            statement="SELECT fc_code FROM silver.sz_fc_master "
            "WHERE fc_code IN ('FC00001', 'FC00002') ORDER BY fc_code",
        )

    @pytest.fixture
    def expected_rows(self) -> tuple[tuple[object, ...], ...]:
        return (("FC00001",), ("FC00002",))

    @pytest.fixture
    def write_query(self) -> CompiledQuery:
        return CompiledQuery(
            engine="clickhouse", statement="INSERT INTO silver.sz_region (fc_code) VALUES ('X')"
        )

    @pytest.fixture
    def principal(self) -> Principal:
        return PRINCIPAL


# ------------------------------------------------------------------ ClickHouse specifics


def _column(table: str, name: str) -> list[object]:
    index = [c.name for c in TABLES_BY_NAME[table].insertable].index(name)
    return [row[index] for row in generate().tables[table]]


async def test_connection_reports_version_and_tables(clickhouse: SourceAdapter) -> None:
    check = await clickhouse.test_connection()
    assert check.ok
    assert re.match(r"ClickHouse \d+\.\d+", check.detail)  # the server's own version
    assert check.detail.endswith(f"{len(TABLES) + len(VIEWS)} tables in silver, bronze")


async def test_introspection_spans_both_databases(clickhouse: SourceAdapter) -> None:
    objects = {f"{o.ref.namespace}.{o.ref.name}": o for o in await clickhouse.introspect()}
    assert len(objects) == len(TABLES) + len(VIEWS) == 134
    assert {o.ref.namespace for o in objects.values()} == {"silver", "bronze"}
    trip = objects["silver.sz_trip"]
    assert trip.kind is ObjectKind.TABLE
    assert (trip.sort_key, trip.primary_key, trip.partition_key) == (("trip_id",), ("trip_id",), ())
    assert trip.estimated_rows == len(_column("silver.sz_trip", "trip_id"))
    assert trip.engine == "ReplacingMergeTree"  # read with FINAL by the Cube model (P2.13)
    types = {c.name: (c.native_type, c.nullable) for c in trip.columns}
    assert types["fc_code"] == ("Nullable(String)", True)
    attendance = objects["bronze.bz_biomax_employee_daily_attendance"]
    assert attendance.primary_key == ("log_date",)  # PRIMARY KEY is a prefix of ORDER BY
    assert attendance.sort_key == ("log_date", "created_ts")
    assert attendance.partition_key == ("toYYYYMM(log_date)",)
    assert "log_date" in {c.name for c in attendance.columns}  # MATERIALIZED, still a column
    assert objects["silver.sz_da_productivity_mv"].kind is ObjectKind.MATERIALIZED_VIEW


async def test_profile_uses_the_seed(clickhouse: SourceAdapter) -> None:
    profiles = {
        p.column: p
        for p in await clickhouse.profile(ObjectRef(namespace="silver", name="sz_trip"), 1_000)
    }
    trips = _column("silver.sz_trip", "trip_id")
    assert profiles["trip_id"].sampled_rows == len(trips)
    assert profiles["trip_id"].distinct_estimate == len(set(trips))
    fc_codes = _column("silver.sz_trip", "fc_code")
    assert profiles["fc_code"].distinct_estimate == len(set(fc_codes) - {None})
    assert profiles["fc_code"].null_fraction == fc_codes.count(None) / len(fc_codes)
    cities = {
        value
        for p in await clickhouse.profile(ObjectRef(namespace="silver", name="sz_fc_master"), 100)
        if p.column == "city"
        for value, _ in p.top_values
    }
    assert cities <= set(CITIES)


async def test_the_query_log_shows_what_ran(clickhouse: SourceAdapter) -> None:
    marker = f"probe_{uuid4().hex[:8]}"
    await clickhouse.execute(
        CompiledQuery(
            engine="clickhouse",
            statement=f"SELECT count() AS {marker} FROM silver.sz_trip",  # noqa: S608 - marker
        ),
        PRINCIPAL,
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
    entries = await clickhouse.read_query_log(datetime.now(UTC) - timedelta(minutes=5), 10_000)
    ours = [e for e in entries if marker in e.statement]
    assert len(ours) == 1
    assert ours[0].user == "harness_ro"
    assert ours[0].rows_read is not None  # a bare count() is answered from metadata


async def test_parameters_are_bound(clickhouse: SourceAdapter) -> None:
    result = await clickhouse.execute(
        CompiledQuery(
            engine="clickhouse",
            statement="SELECT count() FROM silver.sz_trip t "
            "JOIN silver.sz_fc_master f ON f.fc_code = t.fc_code "
            "WHERE f.fc_code = {fc:String}",
            parameters={"fc": "FC00003"},
        ),
        PRINCIPAL,
        max_rows=10,
        timeout_s=10,
    )
    assert result.rows == ((_column("silver.sz_trip", "fc_code").count("FC00003"),),)


async def test_slow_queries_are_stopped_by_the_server(clickhouse: SourceAdapter) -> None:
    # CPU-bound and nearly memory-free, so the time limit (not memory) is what stops it
    huge = CompiledQuery(
        engine="clickhouse",
        statement="SELECT count() FROM numbers(100000000000) WHERE sipHash64(number) = 0",
    )
    with pytest.raises(QueryLimitExceededError, match="159"):
        await clickhouse.execute(huge, PRINCIPAL, max_rows=1, timeout_s=1)


async def test_explain_estimates_a_scan(clickhouse: SourceAdapter) -> None:
    result = await clickhouse.explain(
        CompiledQuery(
            engine="clickhouse",
            statement="SELECT * FROM silver.sz_trip WHERE vehicle_id = 'VEH00003'",
        ),
        PRINCIPAL,
    )
    assert result.estimated_rows_scanned == len(_column("silver.sz_trip", "trip_id"))
    assert "ReadFromMergeTree" in result.plan


async def test_other_database_roles_are_refused(clickhouse: SourceAdapter) -> None:
    other = PRINCIPAL.model_copy(update={"db_role": "finance_ro"})
    with pytest.raises(AccessDeniedError, match="runs as 'harness_ro'"):
        await clickhouse.execute(
            CompiledQuery(engine="clickhouse", statement="SELECT 1"), other, 1, 5
        )


async def test_wrong_password_fails_the_connection_test_without_echoing_it() -> None:
    settings = _settings()
    source = settings.sources["dw_ch"]
    from pydantic import SecretStr

    bad = source.model_copy(update={"password": SecretStr("Wr0ng-pass")})
    adapter = source_adapter_factory(settings, FakeClock(NOW))("dw_ch", bad)
    check = await adapter.test_connection()
    await adapter.close()  # type: ignore[attr-defined]
    assert not check.ok
    assert "Wr0ng-pass" not in check.detail
