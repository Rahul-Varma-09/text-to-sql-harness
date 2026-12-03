"""Seed: the bronze/silver ClickHouse schema (``bronze_silver_schema.sql``, an export of the
real warehouse's DDL) with deterministic generated data whose join keys follow
``schema.POOLS``. Loaders for ClickHouse and the in-memory SQLite fake."""

from testkit.seed.ddl import SCHEMA_FILE, Column, Table, View, parse, statements
from testkit.seed.generate import SEED, Dataset, generate
from testkit.seed.infra import InfraEnv, load_infra_env
from testkit.seed.load import LoadReport, fake_tables, load_clickhouse, sqlite_type
from testkit.seed.schema import (
    ALIASES,
    DATABASES,
    POOLS,
    POOLS_BY_KEY,
    TABLES,
    TABLES_BY_NAME,
    VIEWS,
    KeyPool,
    Relationship,
    alias_joins,
    pool_for,
    relationships,
)

__all__ = [
    "ALIASES",
    "DATABASES",
    "POOLS",
    "POOLS_BY_KEY",
    "SCHEMA_FILE",
    "SEED",
    "TABLES",
    "TABLES_BY_NAME",
    "VIEWS",
    "Column",
    "Dataset",
    "InfraEnv",
    "KeyPool",
    "LoadReport",
    "Relationship",
    "Table",
    "View",
    "alias_joins",
    "fake_tables",
    "generate",
    "load_clickhouse",
    "load_infra_env",
    "parse",
    "pool_for",
    "relationships",
    "sqlite_type",
    "statements",
]
