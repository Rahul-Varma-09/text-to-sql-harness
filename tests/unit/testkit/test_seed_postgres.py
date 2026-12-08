"""P5.3: the seed's Postgres copy, without Postgres: every ClickHouse type maps to a Postgres
one, and the candidate keys name real columns."""

import pytest

from testkit.seed import TABLES_BY_NAME
from testkit.seed.ddl import Column
from testkit.seed.load import PG_FOREIGN_KEYS, PG_TABLES, pg_type


@pytest.mark.parametrize(
    ("clickhouse", "postgres"),
    [
        ("Int8", "smallint"),
        ("UInt32", "bigint"),
        ("UInt64", "numeric(20)"),
        ("Nullable(Float64)", "double precision"),
        ("Decimal(12, 2)", "numeric(12, 2)"),
        ("Decimal64(4)", "text"),  # no (p, s): kept as text rather than guessed
        ("LowCardinality(Nullable(String))", "text"),
        ("Date32", "date"),
        ("DateTime64(3, 'Asia/Kolkata')", "timestamp"),
        ("Bool", "boolean"),
        ("UUID", "uuid"),
        ("Array(String)", "jsonb"),
        ("Map(String, UInt32)", "jsonb"),
    ],
)
def test_types_map(clickhouse: str, postgres: str) -> None:
    assert pg_type(Column(name="c", type=clickhouse)) == postgres


def test_every_mirrored_column_has_a_type() -> None:
    for name in PG_TABLES:
        for column in TABLES_BY_NAME[name].insertable:
            kind = pg_type(column)
            if column.base.startswith(("Int", "UInt", "Float", "Decimal(", "Date")):
                assert kind != "text", f"{name}.{column.name}: {column.type}"


def test_candidate_keys_name_mirrored_columns() -> None:
    for child, column, parent, parent_column in PG_FOREIGN_KEYS:
        assert child in PG_TABLES
        assert parent in PG_TABLES
        TABLES_BY_NAME[child].column(column)
        TABLES_BY_NAME[parent].column(parent_column)
