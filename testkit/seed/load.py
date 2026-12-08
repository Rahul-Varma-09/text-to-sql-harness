"""Load the seed into ClickHouse or Postgres, or build it as in-memory SQLite fake tables.

The ClickHouse load is idempotent: it drops ``bronze`` and ``silver``, runs the exported DDL
verbatim (tables first), inserts the generated rows, then creates the materialized views
(after the inserts, so the seed rows don't also flow through them), and (re)creates the
read-only user the harness queries as.

The Postgres load (P1.4, P5.3) mirrors the tables the starter semantic model reads
(``PG_TABLES``) into the warehouse database ``T2S_PG_WAREHOUSE_DB``, with ClickHouse types as
their Postgres counterparts, the keys the data satisfies declared (primary keys, and foreign
keys along the model's joins), the same two read-only roles, and row-level security on
``silver.sz_vehicle`` that shows the Pune role only Pune's vehicles. Also idempotent.
"""

import json
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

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


# ------------------------------------------------------------------ Postgres

PG_TABLES = (
    "silver.order_summary",
    "silver.customer_master",
    "silver.sz_shipment",
    "silver.sz_trip",
    "silver.sz_items",
    "silver.sz_fc_master",
    "silver.sz_vehicle",
)
"""The tables the starter semantic model reads, mirrored into Postgres."""

PG_FOREIGN_KEYS = (
    ("silver.order_summary", "customer_id", "silver.customer_master", "customer_id"),
    ("silver.sz_items", "sales_order_id", "silver.order_summary", "order_id"),
    ("silver.sz_shipment", "order_id", "silver.order_summary", "order_id"),
    ("silver.sz_shipment", "trip_id", "silver.sz_trip", "trip_id"),
    ("silver.sz_trip", "vehicle_id", "silver.sz_vehicle", "vehicle_id"),
    ("silver.sz_trip", "fc_code", "silver.sz_fc_master", "fc_code"),
)
"""Candidate keys along the model's joins; each is declared only when the data satisfies it."""

_PG_INTEGERS = {
    "Int8": "smallint",
    "UInt8": "smallint",
    "Int16": "smallint",
    "UInt16": "integer",
    "Int32": "integer",
    "UInt32": "bigint",
    "Int64": "bigint",
    "UInt64": "numeric(20)",
}


def pg_type(column: Column) -> str:
    """The Postgres type for a seed column's ClickHouse type."""
    base = column.base
    if base in _PG_INTEGERS:
        return _PG_INTEGERS[base]
    if base.startswith("Float"):
        return "double precision"
    if match := re.match(r"^Decimal(?:\d+)?\((\d+),\s*(\d+)\)$", base):
        return f"numeric({match.group(1)}, {match.group(2)})"
    if base == "Bool":
        return "boolean"
    if base in ("Date", "Date32"):
        return "date"
    if base.startswith("DateTime"):
        return "timestamp"
    if base == "UUID":
        return "uuid"
    if base.startswith(("Array", "Map", "Tuple", "JSON")):
        return "jsonb"
    return "text"


def _pg_value(value: Value, kind: str) -> object:
    if kind == "jsonb":
        from psycopg.types.json import Jsonb

        return None if value is None else Jsonb(value)
    if kind == "boolean" and isinstance(value, int):
        return bool(value)
    return value


def _pg_ident(qualified: str) -> str:
    return ".".join(f'"{part}"' for part in qualified.split("."))


def load_postgres(
    infra: InfraEnv, dataset: Dataset | None = None, tables: tuple[str, ...] = PG_TABLES
) -> LoadReport:
    import psycopg

    dataset = dataset or generate()
    started = time.monotonic()
    admin = {
        "host": infra.host,
        "port": infra.pg_port,
        "user": infra.pg_admin_user,
        "password": infra.pg_admin_password,
        "autocommit": True,
    }
    db = infra.pg_warehouse_db
    with psycopg.connect(dbname="postgres", **admin) as conn:  # type: ignore[arg-type]
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (db,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{db}"')
        for user, password in (
            (infra.ro_user, infra.ro_password),
            (infra.pune_user, infra.pune_password),
        ):
            role = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (user,)).fetchone()
            verb = "ALTER" if role else "CREATE"
            conn.execute(f'{verb} ROLE "{user}" LOGIN PASSWORD {_pg_literal(password)}')
            conn.execute(f'ALTER ROLE "{user}" SET default_transaction_read_only = on')
    rows = 0
    schemas = sorted({name.split(".", 1)[0] for name in tables})
    with psycopg.connect(dbname=db, **admin) as conn:  # type: ignore[arg-type]
        conn.execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
        for schema in schemas:
            conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            conn.execute(f'CREATE SCHEMA "{schema}"')
        for name in tables:
            table = TABLES_BY_NAME[name]
            columns = table.insertable
            kinds = [pg_type(c) for c in columns]
            body = ", ".join(
                f'"{c.name}" {kind}{"" if c.nullable else " NOT NULL"}'
                for c, kind in zip(columns, kinds, strict=True)
            )
            conn.execute(f"CREATE TABLE {_pg_ident(name)} ({body})")
            data = dataset.tables[name]
            names = ", ".join(f'"{c.name}"' for c in columns)
            with conn.cursor().copy(f"COPY {_pg_ident(name)} ({names}) FROM STDIN") as copy:
                for row in data:
                    copy.write_row([_pg_value(v, k) for v, k in zip(row, kinds, strict=True)])
            rows += len(data)
            key = [k for k in table.primary_key if k in {c.name for c in columns}]
            if key and _unique(conn, name, key):
                cols = ", ".join(f'"{k}"' for k in key)
                conn.execute(f"ALTER TABLE {_pg_ident(name)} ADD PRIMARY KEY ({cols})")
        for child, column, parent, parent_column in PG_FOREIGN_KEYS:
            if (
                child in tables
                and parent in tables
                and _references(conn, child, column, parent, parent_column)
            ):
                conn.execute(
                    f'ALTER TABLE {_pg_ident(child)} ADD FOREIGN KEY ("{column}") '
                    f'REFERENCES {_pg_ident(parent)} ("{parent_column}")'
                )
        for schema in schemas:
            conn.execute(f"COMMENT ON SCHEMA \"{schema}\" IS 'the seed, mirrored from ClickHouse'")
        for user in (infra.ro_user, infra.pune_user):
            conn.execute(f'GRANT CONNECT ON DATABASE "{db}" TO "{user}"')
            for schema in schemas:
                conn.execute(f'GRANT USAGE ON SCHEMA "{schema}" TO "{user}"')
                conn.execute(f'GRANT SELECT ON ALL TABLES IN SCHEMA "{schema}" TO "{user}"')
        conn.execute(f'GRANT pg_read_all_stats TO "{infra.ro_user}"')
        if PUNE_TABLE in tables:  # Pune's vehicles only, as ClickHouse's row policy does
            target = _pg_ident(PUNE_TABLE)
            conn.execute(f"ALTER TABLE {target} ENABLE ROW LEVEL SECURITY")
            conn.execute(
                f'CREATE POLICY pune_only ON {target} FOR SELECT TO "{infra.pune_user}" '
                "USING (city = 'Pune')"
            )
            conn.execute(
                f'CREATE POLICY all_rows ON {target} FOR SELECT TO "{infra.ro_user}" USING (true)'
            )
        conn.execute("ANALYZE")
    return LoadReport("postgres", len(tables), 0, rows, time.monotonic() - started)


def _pg_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _unique(conn: Any, name: str, key: list[str]) -> bool:
    cols = ", ".join(f'"{k}"' for k in key)
    nulls = " OR ".join(f'"{k}" IS NULL' for k in key)
    row = conn.execute(
        f"SELECT count(*) = count(DISTINCT ({cols})) AND NOT bool_or({nulls}) "
        f"FROM {_pg_ident(name)}"
    ).fetchone()
    return bool(row and row[0])


def _references(conn: Any, child: str, column: str, parent: str, parent_column: str) -> bool:
    unique = _unique(conn, parent, [parent_column])
    types = conn.execute(
        "SELECT format_type(a.atttypid, a.atttypmod) FROM pg_attribute a "
        "WHERE (a.attrelid, a.attname) IN ((%s::regclass, %s), (%s::regclass, %s))",
        (_pg_ident(child), column, _pg_ident(parent), parent_column),
    ).fetchall()
    if not unique or len({t[0] for t in types}) != 1:
        return False
    orphan = conn.execute(
        f'SELECT 1 FROM {_pg_ident(child)} c WHERE c."{column}" IS NOT NULL AND NOT EXISTS '
        f'(SELECT 1 FROM {_pg_ident(parent)} p WHERE p."{parent_column}" = c."{column}") LIMIT 1'
    ).fetchone()
    return orphan is None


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
