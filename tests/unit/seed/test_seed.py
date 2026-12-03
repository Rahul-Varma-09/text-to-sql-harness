"""The seed: the exported bronze/silver DDL parses completely, the generated rows fit every
column's type, and the join keys honour their pools (the ground truth for P1.7)."""

from collections import Counter
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from harness.core import (
    CompiledQuery,
    FakeClock,
    InMemorySourceAdapter,
    Principal,
    PrincipalKind,
    Role,
)
from testkit.seed import (
    ALIASES,
    POOLS,
    TABLES,
    TABLES_BY_NAME,
    VIEWS,
    alias_joins,
    fake_tables,
    generate,
    pool_for,
    relationships,
    statements,
)
from testkit.seed.ddl import Column, split_top_level
from testkit.seed.generate import _rows

DATA = generate()


def _accepts(column: Column, value: object) -> bool:
    base = column.base
    if base in {"String"}:
        return isinstance(value, str)
    if base == "Array(String)":
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    if base == "Bool":
        return isinstance(value, bool)
    if base == "Date":
        return isinstance(value, date) and not isinstance(value, datetime)
    if base.startswith("DateTime"):
        return isinstance(value, datetime)
    if base.startswith("Decimal"):
        return isinstance(value, Decimal)
    if base.startswith("Float"):
        return isinstance(value, float)
    return isinstance(value, int) and not isinstance(value, bool)


def test_the_export_parses_completely() -> None:
    assert len(TABLES) == 129
    assert len(VIEWS) == 5
    assert {t.database for t in TABLES} == {"bronze", "silver"}
    assert len(statements()) == 2 + 129 + 5  # databases, tables, views
    assert sum(len(t.columns) for t in TABLES) == 2771
    computed = Counter(c.value_kind for t in TABLES for c in t.columns if not c.insertable)
    assert computed == {"MATERIALIZED": 13}


def test_table_clauses() -> None:
    attendance = TABLES_BY_NAME["bronze.bz_biomax_employee_daily_attendance"]
    assert (attendance.engine, attendance.order_by, attendance.primary_key) == (
        "MergeTree",
        ("log_date", "created_ts"),
        ("log_date",),
    )
    assert attendance.partition_by == "toYYYYMM(log_date)"
    assert attendance.column("log_date").value_kind == "MATERIALIZED"
    assert attendance.column("created_ts").value_kind == "DEFAULT"
    fc_master = TABLES_BY_NAME["silver.sz_fc_master"]
    assert fc_master.replacing
    assert fc_master.order_by == ("fc_code",)
    assert TABLES_BY_NAME["silver.sz_items"].order_by == ("fc_code", "sales_order_id", "id")


def test_types_unwrap() -> None:
    column = Column("x", "LowCardinality(Nullable(String))")
    assert (column.base, column.nullable) == ("String", True)
    assert split_top_level("a, toYYYYMM(b, c), 'x,y'") == ["a", "toYYYYMM(b, c)", "'x,y'"]


def test_deterministic_and_about_ten_thousand_rows() -> None:
    assert set(DATA.tables) == {t.qualified for t in TABLES}
    assert 9_000 <= DATA.row_count <= 12_000
    table = TABLES_BY_NAME["silver.sz_trip"]
    assert _rows(table) == DATA.tables[table.qualified]  # per-table stream: reproducible


@pytest.mark.parametrize("table", TABLES, ids=lambda t: t.qualified)
def test_rows_fit_the_column_types(table: object) -> None:
    from testkit.seed import Table

    assert isinstance(table, Table)
    rows = DATA.tables[table.qualified]
    assert rows
    columns = table.insertable
    for row in rows:
        assert len(row) == len(columns)
        for column, value in zip(columns, row, strict=True):
            if value is None:
                assert column.nullable, f"{table.qualified}.{column.name} is not Nullable"
            else:
                assert _accepts(column, value), (table.qualified, column.name, column.type, value)


def test_owners_hold_every_pool_value_once_and_children_draw_from_the_pool() -> None:
    for pool in POOLS:
        owner = TABLES_BY_NAME[pool.owner]
        index = [c.name for c in owner.insertable].index(pool.key)
        values = [row[index] for row in DATA.tables[pool.owner]]
        assert len(values) == len(set(values)) == pool.size, pool.key
        assert set(values) == set(pool.values), pool.key
    for rel in (*relationships(), *alias_joins()):
        table = TABLES_BY_NAME[rel.table]
        index = [c.name for c in table.insertable].index(rel.column)
        drawn_from = pool_for(table, table.column(rel.column))
        assert drawn_from is not None
        present = {row[index] for row in DATA.tables[rel.table]} - {None}
        assert present <= set(drawn_from.values), rel.subject


def test_ground_truth() -> None:
    truth = {r.subject for r in relationships()}
    assert len(truth) == 129
    assert "silver.sz_trip.fc_code->silver.sz_fc_master.fc_code" in truth
    assert "silver.sz_trip.da_employee_id->silver.sz_employee.employee_id" in truth  # suffix
    assert "silver.sz_trip_temp.trip_id->silver.sz_trip.trip_id" in truth  # a copy's own key
    # a String copy of the Int64 customer key matches only after a cast: not a join as stored
    assert not any(s.startswith("silver.sz_shipment.customer_id->") for s in truth)
    raw = {r.subject for r in alias_joins()}
    assert "silver.sz_boxes.fccode->silver.sz_fc_master.fc_code" in raw
    assert {r.column for r in alias_joins()} <= set(ALIASES)
    assert not truth & raw


def test_unrelated_identifiers_never_overlap() -> None:
    """``id`` and ``batch_id`` columns outside the pools are unique to their table."""
    ids = {
        t.qualified: {
            row[[c.name for c in t.insertable].index("batch_id")]
            for row in DATA.tables[t.qualified]
        }
        for t in TABLES
        if "batch_id" in {c.name for c in t.insertable}
    }
    tables = list(ids)
    assert len(tables) > 10
    for i, a in enumerate(tables):
        for b in tables[i + 1 :]:
            assert not (ids[a] & ids[b]) - {None}, (a, b)


async def test_the_fake_is_namespaced_and_queryable() -> None:
    fakes = fake_tables(["silver.sz_trip", "silver.sz_fc_master", "bronze.bz_region"])
    adapter = InMemorySourceAdapter("dw", fakes, clock=FakeClock(datetime(2026, 12, 1, tzinfo=UTC)))
    refs = {f"{o.ref.namespace}.{o.ref.name}" for o in await adapter.introspect()}
    assert refs == {"silver.sz_trip", "silver.sz_fc_master", "bronze.bz_region"}
    principal = Principal(
        subject_id="t", kind=PrincipalKind.USER, display_name="T",
        roles=frozenset({Role.VIEWER}), db_role="harness_ro",
    )  # fmt: skip
    result = await adapter.execute(
        CompiledQuery(
            engine="memory",
            statement=(
                "SELECT count(*) FROM silver.sz_trip t "
                "JOIN silver.sz_fc_master f ON f.fc_code = t.fc_code"
            ),
        ),
        principal,
        max_rows=1,
        timeout_s=5,
    )
    joined = result.rows[0][0]
    trips_with_fc = sum(
        1
        for row in DATA.tables["silver.sz_trip"]
        if row[[c.name for c in TABLES_BY_NAME["silver.sz_trip"].insertable].index("fc_code")]
    )
    assert joined == trips_with_fc  # every trip's fc_code exists in the master
