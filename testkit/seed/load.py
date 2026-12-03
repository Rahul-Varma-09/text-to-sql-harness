"""Load the seed into ClickHouse, or build it as in-memory SQLite fake tables.

The ClickHouse load is idempotent: it drops ``bronze`` and ``silver``, runs the exported DDL
verbatim (tables first), inserts the generated rows, then creates the materialized views
(after the inserts, so the seed rows don't also flow through them), and (re)creates the
read-only user the harness queries as.
"""

import json
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

import clickhouse_connect

from harness.core import FakeTable
from testkit.seed.ddl import Column, statements
from testkit.seed.generate import Dataset, Value, generate
from testkit.seed.infra import InfraEnv
from testkit.seed.schema import DATABASES, TABLES, TABLES_BY_NAME, VIEWS

_NUMERIC_PARAMS = re.compile(r"^(\w+)\(([\d,\s]+)\)$")


@dataclass(frozen=True)
class LoadReport:
    engine: str
    tables: int
    views: int
    rows: int
    seconds: float


# ------------------------------------------------------------------ ClickHouse


PUNE_TABLE = "silver.sz_vehicle"
"""The table the Pune role's row policy filters."""


def _ch_quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def load_clickhouse(infra: InfraEnv, dataset: Dataset | None = None) -> LoadReport:
    dataset = dataset or generate()
    started = time.monotonic()
    client = clickhouse_connect.get_client(
        host=infra.host,
        port=infra.ch_http_port,
        username=infra.ch_admin_user,
        password=infra.ch_admin_password,
    )
    try:
        for database in DATABASES:
            client.command(f"DROP DATABASE IF EXISTS {database} SYNC")
        ddl = statements()
        views = [s for s in ddl if s.startswith("CREATE MATERIALIZED VIEW")]
        for statement in ddl:
            if statement not in views:
                client.command(statement)
        for table in TABLES:
            rows = dataset.tables[table.qualified]
            if rows:
                client.insert(
                    table.qualified,
                    [list(row) for row in rows],
                    column_names=[c.name for c in table.insertable],
                )
        for statement in views:
            client.command(statement)
        user, password = infra.ro_user, _ch_quote(infra.ro_password)
        client.command(f"DROP USER IF EXISTS {user}")
        client.command(
            f"CREATE USER {user} IDENTIFIED WITH sha256_password BY {password} "
            # readonly = 2: no writes, but per-query limits (max_execution_time,
            # max_result_rows) can still be set; readonly = 1 would forbid those too.
            "SETTINGS readonly = 2"
        )
        for database in DATABASES:
            client.command(f"GRANT SELECT ON {database}.* TO {user}")
        client.command(f"GRANT SELECT ON system.query_log TO {user}")
        # a second role for row-policy tests (P3.7): Pune's vehicles only; every other user
        # keeps every row through an explicit policy (a table with any row policy shows
        # nothing to users no policy names)
        pune, pune_password = infra.pune_user, _ch_quote(infra.pune_password)
        client.command(f"DROP ROW POLICY IF EXISTS pune_only ON {PUNE_TABLE}")
        client.command(f"DROP ROW POLICY IF EXISTS all_rows ON {PUNE_TABLE}")
        client.command(f"DROP USER IF EXISTS {pune}")
        client.command(
            f"CREATE USER {pune} IDENTIFIED WITH sha256_password BY {pune_password} "
            "SETTINGS readonly = 2"
        )
        for database in DATABASES:
            client.command(f"GRANT SELECT ON {database}.* TO {pune}")
        client.command(f"CREATE ROW POLICY pune_only ON {PUNE_TABLE} USING city = 'Pune' TO {pune}")
        client.command(f"CREATE ROW POLICY all_rows ON {PUNE_TABLE} USING 1 TO ALL EXCEPT {pune}")
    finally:
        client.close()
    return LoadReport(
        "clickhouse", len(TABLES), len(VIEWS), dataset.row_count, time.monotonic() - started
    )


# ------------------------------------------------------------------ SQLite fake


def sqlite_type(column: Column) -> str:
    """A declared type SQLite accepts that still reads like the ClickHouse one:
    ``Decimal(12, 2)`` stays, ``DateTime('UTC')`` becomes ``DateTime``, ``Array(String)``
    becomes ``Array``."""
    base = column.base
    if "(" not in base or _NUMERIC_PARAMS.match(base):
        return base
    return base.split("(", 1)[0]


def _sqlite_value(value: Value) -> int | float | str | None:
    match value:
        case bool():
            return int(value)
        case Decimal():
            return float(value)
        case datetime():
            return value.strftime("%Y-%m-%d %H:%M:%S")
        case date():
            return value.isoformat()
        case list():
            return json.dumps(value)
        case _:
            return value


def fake_tables(
    names: Iterable[str] | None = None, dataset: Dataset | None = None
) -> list[FakeTable]:
    """The seed as namespaced FakeTables for InMemorySourceAdapter: all tables, or the
    qualified ``names`` given (unit tests use a handful to stay fast). Computed
    (MATERIALIZED/ALIAS) columns are left out; the primary key is ClickHouse's."""
    dataset = dataset or generate()
    chosen = [TABLES_BY_NAME[n] for n in names] if names is not None else list(TABLES)
    fakes = []
    for table in chosen:
        columns = table.insertable
        names_ = {c.name for c in columns}
        fakes.append(
            FakeTable(
                namespace=table.database,
                name=table.name,
                engine=table.engine,
                columns=tuple((c.name, sqlite_type(c)) for c in columns),
                rows=tuple(
                    tuple(_sqlite_value(v) for v in row) for row in dataset.tables[table.qualified]
                ),
                primary_key=tuple(k for k in table.primary_key if k in names_),
                nullable=frozenset(c.name for c in columns if c.nullable),
            )
        )
    return fakes
