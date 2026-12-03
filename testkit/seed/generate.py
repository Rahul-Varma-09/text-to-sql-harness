"""Deterministic synthetic rows for every table of the bronze/silver schema.

Values follow the column's ClickHouse type and, for strings, hints in its name (dates,
statuses, cities, phone numbers...). Join keys come from the key pools (``schema.POOLS``):

- a key's **owner** holds every pool value exactly once;
- a ReplacingMergeTree whose sorting key is a single pool column (the ``_temp``/``_test``
  copies) holds distinct pool values, as its engine would leave it;
- every other key column draws from the pool with repeats.

Identifier-like columns outside the pools get values unique to their table and column, so
two unrelated ``id`` or ``batch_id`` columns never overlap by accident. Each table has its
own random stream, so changing one table never changes another's rows.
"""

import json
import re
import zlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from functools import cache
from random import Random

from testkit.seed.ddl import Column, Table
from testkit.seed.schema import POOLS, POOLS_BY_KEY, TABLES, KeyPool, pool_for

SEED = 20261201
ROWS = 80
"""Rows per table that is not a key owner."""
NULL_RATE = 0.08
START = datetime(2026, 1, 1)
DAYS = 330

Value = str | int | float | bool | Decimal | date | datetime | list[str] | None

_ID = re.compile(r"(^|_)(id|code|no|number|key)$|id$", re.I)
_TIME = re.compile(r"date|time|_ts$|^ts$|_at$|_dt$|^dt$|ts$", re.I)
_PHONE = re.compile(r"phone|mobile|contact", re.I)
_JSON = re.compile(r"payload|^event$|^context$|json|^raw", re.I)
_LABEL = re.compile(
    r"status|type|category|segment|mode|state|level|flag|reason|class|tier|shift|form|slot",
    re.I,
)
_CITY = re.compile(r"city", re.I)
CITIES = ("Mumbai", "Pune", "Bengaluru", "Delhi", "Hyderabad", "Chennai", "Kolkata", "Jaipur")
_DECIMAL = re.compile(r"Decimal\((\d+),\s*(\d+)\)")
_INT_BOUNDS = {
    "Int8": (0, 100),
    "UInt8": (0, 200),
    "UInt16": (0, 5_000),
    "Int32": (0, 100_000),
    "UInt32": (0, 100_000),
    "Int64": (0, 1_000_000),
    "UInt64": (0, 1_000_000),
}


@dataclass(frozen=True)
class Dataset:
    tables: dict[str, tuple[tuple[Value, ...], ...]]
    """Rows per qualified table, over the table's insertable columns in order."""

    @property
    def row_count(self) -> int:
        return sum(len(rows) for rows in self.tables.values())


def _tag(table: Table, column: Column) -> int:
    return zlib.crc32(f"{table.qualified}.{column.name}".encode()) % 9_000 + 1_000


def _moment(rng: Random) -> datetime:
    return START + timedelta(seconds=rng.randrange(DAYS * 86_400))


def _pooled(pool: KeyPool, value: str | int, column: Column) -> Value:
    """A pool value in the column's own type (a String copy of an integer key gets text)."""
    if isinstance(value, int) and column.base == "String":
        return str(value)
    return value


def _string(table: Table, column: Column, i: int, rng: Random, unique: bool) -> str:
    name = column.name
    if _ID.search(name):
        n = i if unique else rng.randrange(ROWS * 4)
        return f"{name.lower()}-{_tag(table, column)}-{n}"
    if _TIME.search(name):
        # shaped by name, so expressions like concat(triggerdate, ' ', triggertime) parse
        lowered = name.lower()
        if lowered.endswith("date"):
            return _moment(rng).strftime("%Y-%m-%d")
        if lowered.endswith("time") and "date" not in lowered:
            return _moment(rng).strftime("%H:%M:%S")
        return _moment(rng).strftime("%Y-%m-%d %H:%M:%S")
    if "email" in name.lower():
        return f"user{rng.randrange(10_000)}@example.in"
    if _PHONE.search(name):
        return f"9{rng.randrange(10**9):09d}"
    if _JSON.search(name):
        return json.dumps({"seq": i, "kind": f"k{rng.randrange(4)}"})
    if _CITY.search(name):
        return rng.choice(CITIES)
    if _LABEL.search(name):
        return f"{name.lower()}_{rng.randrange(4)}"
    return f"{name} {rng.randrange(1_000)}"


def _value(table: Table, column: Column, i: int, rng: Random, unique: bool) -> Value:
    base = column.base
    if base == "String":
        return _string(table, column, i, rng, unique)
    if base == "Array(String)":
        return [f"{column.name}_{rng.randrange(5)}" for _ in range(rng.randrange(3))]
    if base == "Bool":
        return rng.random() < 0.5
    if base == "Date":
        return (START + timedelta(days=rng.randrange(DAYS))).date()
    if base.startswith("DateTime"):
        return _moment(rng)
    if match := _DECIMAL.match(base):
        precision, scale = int(match.group(1)), int(match.group(2))
        top = min(10 ** (precision - scale) - 1, 50_000)
        return Decimal(str(round(rng.uniform(0, top), scale)))
    if base.startswith("Float"):
        return round(rng.uniform(0, 1_000), 2)
    if base in _INT_BOUNDS:
        low, high = _INT_BOUNDS[base]
        if column.name.lower().startswith(("is_", "has_")):
            return rng.randrange(2)
        if _ID.search(column.name) and high >= 100_000:
            return _tag(table, column) * 100_000 + (i if unique else rng.randrange(ROWS * 4))
        return rng.randrange(low, high)
    raise ValueError(f"no generator for {table.qualified}.{column.name} {column.type}")


def _rows(table: Table) -> tuple[tuple[Value, ...], ...]:
    rng = Random(f"{SEED}:{table.qualified}")
    columns = table.insertable
    pools = {c.name: pool_for(table, c) for c in columns}
    owned = next((p for p in POOLS if p.owner == table.qualified), None)
    single = table.order_by[0] if table.replacing and len(table.order_by) == 1 else None
    distinct: dict[str, list[str | int]] = {}
    if owned is not None:
        distinct[owned.key] = list(owned.values)
    elif single and (pool := pools.get(single)) is not None:
        distinct[single] = rng.sample(pool.values, min(ROWS, pool.size))
    count = len(next(iter(distinct.values()))) if distinct else ROWS
    rows: list[tuple[Value, ...]] = []
    for i in range(count):
        row: list[Value] = []
        for column in columns:
            pool = pools[column.name]
            if column.name in distinct:
                value: Value = _pooled(
                    pool or POOLS_BY_KEY[column.name], distinct[column.name][i], column
                )
            elif column.nullable and column.name not in table.order_by and rng.random() < NULL_RATE:
                value = None
            elif pool is not None:
                value = _pooled(pool, rng.choice(pool.values), column)
            else:
                value = _value(table, column, i, rng, unique=column.name == single)
            row.append(value)
        rows.append(tuple(row))
    if table.replacing:
        # ReplacingMergeTree collapses rows with equal sorting keys, even within one insert
        key = [i for i, c in enumerate(columns) if c.name in table.order_by]
        seen: set[tuple[str, ...]] = set()
        unique: list[tuple[Value, ...]] = []
        for generated in rows:
            sort_key = tuple(json.dumps(generated[i], default=str) for i in key)
            if sort_key not in seen:
                seen.add(sort_key)
                unique.append(generated)
        rows = unique
    return tuple(rows)


@cache
def generate() -> Dataset:
    """Rows for every table; cached (deterministic and immutable)."""
    return Dataset({table.qualified: _rows(table) for table in TABLES})
