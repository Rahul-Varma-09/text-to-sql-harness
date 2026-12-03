"""T3: the bronze/silver seed loads into ClickHouse in under 30 s (the exported DDL verbatim,
materialized views last), and the harness's read-only user can read it but not change it.
Needs `make infra-up`."""

import socket
import time

import clickhouse_connect
import httpx
import pytest

from testkit.seed import DATABASES, TABLES, VIEWS, generate, load_clickhouse, load_infra_env

LOAD_BUDGET_S = 30
REFUSED = r"ACCESS_DENIED|READONLY|readonly"
"""ClickHouse refuses writes by missing grant first, then by the user's readonly setting."""
INFRA = load_infra_env()
COUNTS = {name: len(rows) for name, rows in generate().tables.items()}


def _reachable(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(1)
        return sock.connect_ex((INFRA.host, port)) == 0


@pytest.fixture(scope="module", autouse=True)
def stack_is_up() -> None:
    down = [
        name
        for name, port in (
            ("postgres", INFRA.pg_port),
            ("clickhouse", INFRA.ch_http_port),
            ("qdrant", INFRA.qdrant_port),
            ("redis", INFRA.redis_port),
        )
        if not _reachable(port)
    ]
    if down:
        pytest.fail(f"integration stack not running ({', '.join(down)}); run `make infra-up`")


@pytest.mark.clickhouse
def test_clickhouse_seed_loads_within_budget() -> None:
    started = time.monotonic()
    report = load_clickhouse(INFRA)
    assert time.monotonic() - started < LOAD_BUDGET_S
    assert (report.tables, report.views, report.rows) == (129, 5, sum(COUNTS.values()))
    client = clickhouse_connect.get_client(
        host=INFRA.host,
        port=INFRA.ch_http_port,
        username=INFRA.ro_user,
        password=INFRA.ro_password,
    )
    try:
        for name, count in COUNTS.items():
            assert client.command(f"SELECT count() FROM {name}") == count, name  # noqa: S608
        objects = client.query(
            "SELECT database, name, engine, sorting_key, partition_key FROM system.tables "
            "WHERE database IN ('bronze', 'silver')"
        ).result_rows
        engines = {f"{db}.{name}": (engine, key, part) for db, name, engine, key, part in objects}
        assert len(engines) == len(TABLES) + len(VIEWS)
        assert engines["silver.sz_fc_master"][:2] == ("ReplacingMergeTree", "fc_code")
        assert engines["silver.sz_da_productivity_mv"][0] == "MaterializedView"
        # computed columns are filled by ClickHouse from the generated strings
        assert (
            client.command(
                "SELECT countIf(log_date IS NULL) FROM bronze.bz_biomax_employee_daily_attendance"
            )
            == 0
        )
        # views were created after the load, so the seed rows did not also flow through them
        assert (
            client.command("SELECT count() FROM silver.sz_da_productivity")
            == COUNTS["silver.sz_da_productivity"]
        )
        with pytest.raises(clickhouse_connect.driver.exceptions.DatabaseError, match=REFUSED):
            client.command("TRUNCATE TABLE silver.sz_trip")
    finally:
        client.close()


@pytest.mark.clickhouse
@pytest.mark.parametrize("database", DATABASES)
def test_clickhouse_read_only_user_cannot_insert(database: str) -> None:
    client = clickhouse_connect.get_client(
        host=INFRA.host,
        port=INFRA.ch_http_port,
        username=INFRA.ro_user,
        password=INFRA.ro_password,
    )
    name = next(t for t in TABLES if t.database == database).qualified
    copy_a_row = f"INSERT INTO {name} SELECT * FROM {name} LIMIT 1"  # noqa: S608 - seed table
    try:
        with pytest.raises(clickhouse_connect.driver.exceptions.DatabaseError, match=REFUSED):
            client.command(copy_a_row)
    finally:
        client.close()


def test_qdrant_is_ready() -> None:
    response = httpx.get(f"http://{INFRA.host}:{INFRA.qdrant_port}/readyz", timeout=5)
    assert response.status_code == 200


def test_redis_answers_ping() -> None:
    with socket.create_connection((INFRA.host, INFRA.redis_port), timeout=2) as sock:
        sock.sendall(b"PING\r\n")
        assert sock.recv(16) == b"+PONG\r\n"
