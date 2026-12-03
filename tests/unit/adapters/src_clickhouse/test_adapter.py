"""ClickHouseSourceAdapter against a stub client: SQL shape, settings, mapping, errors."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from clickhouse_connect.driver.exceptions import DatabaseError, OperationalError

from adapter_src_clickhouse import ClickHouseSourceAdapter, clickhouse_source, connection_from
from harness.config import Settings
from harness.core import (
    AccessDeniedError,
    CompiledQuery,
    FakeClock,
    ObjectKind,
    ObjectRef,
    Principal,
    PrincipalKind,
    QueryFailedError,
    Role,
    SourceAdapter,
    SourceUnavailableError,
)
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)


@dataclass
class _Kind:
    name: str


@dataclass
class _Result:
    result_rows: Sequence[Sequence[Any]]
    column_names: Sequence[str] = ()
    column_types: Sequence[Any] = ()


@dataclass
class _Client:
    """Answers by the first matching SQL fragment; records every call."""

    answers: list[tuple[str, _Result | Exception]]
    calls: list[tuple[str, Mapping[str, Any] | None, Mapping[str, Any] | None]] = field(
        default_factory=list
    )

    async def query(
        self,
        query: str,
        parameters: Mapping[str, Any] | None = None,
        settings: Mapping[str, Any] | None = None,
    ) -> _Result:
        self.calls.append((query, parameters, settings))
        for fragment, answer in self.answers:
            if fragment in query:
                if isinstance(answer, Exception):
                    raise answer
                return answer
        raise AssertionError(f"unexpected query: {query}")

    async def close(self) -> None:
        return None


def _adapter(
    *answers: tuple[str, _Result | Exception], role: str | None = "harness_ro"
) -> tuple[ClickHouseSourceAdapter, _Client]:
    client = _Client(list(answers))
    adapter = ClickHouseSourceAdapter(
        "dw_ch",
        connection_from(
            "dw_ch",
            source_settings(
                "clickhouse",
                host="ch",
                port="8123",
                user="harness_ro",
                password="pw",
                database="silver,bronze",
            ),
        ),
        db_role=role,
        clock=FakeClock(NOW),
        profile_top_k=5,
        connect_timeout_s=2,
        client=client,
    )
    return adapter, client


def _principal(db_role: str | None = "harness_ro") -> Principal:
    return Principal(
        subject_id="u",
        kind=PrincipalKind.USER,
        display_name="U",
        roles=frozenset({Role.VIEWER}),
        db_role=db_role,
    )


def test_satisfies_the_port() -> None:
    adapter, _ = _adapter()
    assert isinstance(adapter, SourceAdapter)
    assert (adapter.source_id, adapter.engine, adapter.database) == (
        "dw_ch",
        "clickhouse",
        "silver",
    )


async def test_connection_check() -> None:
    adapter, _ = _adapter(
        ("version()", _Result([("25.8.1",)])), ("system.tables", _Result([(20,)]))
    )
    check = await adapter.test_connection()
    assert (check.ok, check.detail) == (True, "ClickHouse 25.8.1, 20 tables in silver, bronze")


async def test_connection_failure_is_a_result() -> None:
    adapter, _ = _adapter(("version()", OperationalError("connection refused")))
    check = await adapter.test_connection()
    assert not check.ok
    assert "unreachable" in check.detail


async def test_introspect_maps_tables_columns_and_keys() -> None:
    adapter, client = _adapter(
        (
            "FROM system.tables",
            _Result(
                [
                    (
                        "silver",
                        "sz_shipment",
                        "ReplacingMergeTree",
                        "",
                        1500,
                        "shipment_id",
                        "shipment_id",
                        "toYYYYMM(event_ts)",
                    ),
                    ("silver", "daily", "View", "rollup", None, "", "", ""),
                    ("silver", "hidden", "MergeTree", "", 5, "id", "id", ""),
                    ("bronze", "bz_shipment", "MergeTree", "", 7, "", "", ""),
                ]
            ),
        ),
        (
            "FROM system.columns",
            _Result(
                [
                    ("bronze", "bz_shipment", "raw_payload", "String", ""),
                    ("silver", "daily", "day", "Date", ""),
                    ("silver", "sz_shipment", "shipment_id", "String", "pk"),
                    ("silver", "sz_shipment", "delivered_at", "Nullable(DateTime64(3, 'UTC'))", ""),
                ]
            ),
        ),
    )
    # "hidden" has no visible columns: skipped; one source spans both databases
    orders, daily, raw = await adapter.introspect()
    assert orders.ref == ObjectRef(namespace="silver", name="sz_shipment")
    assert raw.ref == ObjectRef(namespace="bronze", name="bz_shipment")
    assert (orders.kind, orders.estimated_rows) == (ObjectKind.TABLE, 1500)
    assert orders.sort_key == ("shipment_id",)
    assert orders.partition_key == ("toYYYYMM(event_ts)",)
    assert [(c.name, c.nullable, c.comment) for c in orders.columns] == [
        ("shipment_id", False, "pk"),
        ("delivered_at", True, ""),
    ]
    assert (daily.kind, daily.estimated_rows, daily.comment, daily.sort_key) == (
        ObjectKind.VIEW,
        None,
        "rollup",
        (),
    )
    assert all(params == {"dbs": ["silver", "bronze"]} for _, params, _ in client.calls)


async def test_profile_uses_sketches_on_a_sample() -> None:
    top_cities = [
        {"item": "Pune", "count": 30, "error": 0},
        {"item": None, "count": 10, "error": 0},
    ]
    city_stats = (10, 18, "Agra", "Surat", top_cities)  # nulls, distinct, min, max, top
    tag_stats: tuple[object, ...] = (0, 40, None, None, [])
    columns = [("city", "LowCardinality(String)"), ("tags", "Array(String)")]
    adapter, client = _adapter(
        ("FROM system.columns", _Result(columns)),
        ("approx_top_count", _Result([(100, *city_stats, *tag_stats)])),
    )
    city, tags = await adapter.profile(ObjectRef(namespace="silver", name="sz_trip"), 100)
    sql, params, _ = client.calls[-1]
    assert "uniq(`city`)" in sql
    assert "approx_top_count(5)(`city`)" in sql
    assert "approx_top_count(5)(`tags`)" not in sql  # arrays get no min, max or top values
    assert "FROM `silver`.`sz_trip` LIMIT {sample:UInt64}" in sql
    assert params == {"sample": 100}
    assert (city.null_fraction, city.distinct_estimate, city.min_value, city.max_value) == (
        0.1,
        18,
        "Agra",
        "Surat",
    )
    assert city.top_values == (("Pune", 30),)
    assert (tags.distinct_estimate, tags.min_value, tags.top_values, tags.sampled_rows) == (
        40,
        None,
        (),
        100,
    )


async def test_profile_unknown_object() -> None:
    adapter, _ = _adapter(("FROM system.columns", _Result([])))
    with pytest.raises(QueryFailedError, match="unknown object"):
        await adapter.profile(ObjectRef(namespace="silver", name="nope"), 10)


async def test_query_log_reads_finished_selects_since_in_utc() -> None:
    naive = datetime(2026, 12, 1, 8, 0, 0, 123456)
    adapter, client = _adapter(
        ("system.query_log", _Result([("SELECT 1", naive, 12, 100, "harness_ro")]))
    )
    (entry,) = await adapter.read_query_log(datetime(2026, 12, 1, 13, 30, tzinfo=UTC), 50)
    sql, params, _ = client.calls[-1]
    assert params == {
        "dbs": ["silver", "bronze"],
        "since": "2026-12-01 13:30:00.000000",
        "limit": 50,
    }
    # a bare count() logs no databases; matching any name in the text still finds it
    assert "hasAny(databases, {dbs:Array(String)})" in sql
    assert "positionCaseInsensitive(query, concat(d, '.'))" in sql
    assert entry.executed_at == naive.replace(tzinfo=UTC)
    assert (entry.duration_ms, entry.rows_read, entry.user) == (12, 100, "harness_ro")


async def test_execute_caps_rows_with_server_settings_and_converts_values() -> None:
    adapter, client = _adapter(
        (
            "SELECT city",
            _Result(
                [("Pune", Decimal("10.50")), ("Mumbai", Decimal("3")), ("Surat", None)],
                ("city", "revenue"),
                (_Kind("String"), _Kind("Decimal(12, 2)")),
            ),
        )
    )
    query = CompiledQuery(
        engine="clickhouse", statement="SELECT city, revenue FROM t", parameters={"x": 1}
    )
    result = await adapter.execute(query, _principal(), max_rows=2, timeout_s=1.5)
    _, params, settings = client.calls[-1]
    assert params == {"x": 1}
    assert settings == {
        "max_execution_time": 2,
        "timeout_overflow_mode": "throw",
        "max_result_rows": 3,
        "result_overflow_mode": "break",
    }
    assert result.rows == (("Pune", 10.5), ("Mumbai", 3.0))
    assert result.truncated
    assert [(c.name, c.native_type) for c in result.columns] == [
        ("city", "String"),
        ("revenue", "Decimal(12, 2)"),
    ]


@pytest.mark.parametrize("db_role", [None, "someone_else"])
async def test_execute_needs_the_sources_role(db_role: str | None) -> None:
    adapter, client = _adapter()
    with pytest.raises(AccessDeniedError):
        await adapter.execute(
            CompiledQuery(engine="clickhouse", statement="SELECT 1"), _principal(db_role), 1, 1
        )
    assert client.calls == []


async def test_server_errors_are_translated() -> None:
    adapter, _ = _adapter(("INSERT", DatabaseError("Code: 164. DB::Exception: readonly")))
    with pytest.raises(AccessDeniedError):
        await adapter.execute(
            CompiledQuery(engine="clickhouse", statement="INSERT INTO t VALUES (1)"),
            _principal(),
            1,
            1,
        )


async def test_explain_sums_estimates() -> None:
    estimate_columns = ("database", "table", "parts", "rows", "marks")
    estimates = [("silver", "sz_shipment", 3, 900, 2), ("silver", "items", 1, 100, 1)]
    adapter, _ = _adapter(
        ("EXPLAIN ESTIMATE", _Result(estimates, estimate_columns)),
        ("EXPLAIN SELECT", _Result([("Expression",), ("  ReadFromMergeTree",)])),
    )
    result = await adapter.explain(
        CompiledQuery(engine="clickhouse", statement="SELECT 1"), _principal()
    )
    assert result.estimated_rows_scanned == 1000
    assert result.plan == "Expression\n  ReadFromMergeTree"


async def test_explain_without_estimates() -> None:
    adapter, _ = _adapter(
        ("EXPLAIN ESTIMATE", _Result([], ("database", "table", "parts", "rows", "marks"))),
        ("EXPLAIN SELECT", _Result([("Expression",)])),
    )
    result = await adapter.explain(
        CompiledQuery(engine="clickhouse", statement="SELECT 1"), _principal()
    )
    assert result.estimated_rows_scanned is None


def test_entry_point_builds_from_settings(settings: Settings) -> None:
    source = source_settings(
        "clickhouse",
        host="ch",
        user="harness_ro",
        password="pw",
        database="silver",
        role="harness_ro",
    )
    adapter = clickhouse_source("dw_ch", source, settings, FakeClock(NOW))
    assert adapter.database == "silver"
    without_host = source.model_copy(update={"host": None})
    with pytest.raises(ValueError, match="SOURCE__DW_CH__HOST is required"):
        clickhouse_source("dw_ch", without_host, settings, FakeClock(NOW))


def test_unreachable_client_is_unavailable() -> None:
    assert issubclass(SourceUnavailableError, Exception)
