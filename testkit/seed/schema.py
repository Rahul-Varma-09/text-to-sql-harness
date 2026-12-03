"""The seed schema: the bronze/silver ClickHouse export, plus the join keys the generated
data honours, which are the ground truth for relationship inference.

The export declares no foreign keys (ClickHouse has none). Joins live in shared column
names: ``fc_code`` in about forty tables, ``shipment_id``, ``trip_id``... Each key below has
one **owner** (the master table whose sorting key it is) and a pool of values. Every column
named like the key, or ending in ``_<key>`` (``da_employee_id``, ``sales_order_id``), draws
from the pool, so joins really match. Raw-layer spellings (``fccode``, ``shipmentid``) draw
from the pool too, but no name rule can tie them to the key: they are the joins only a query
log reveals (``alias_joins``).
"""

from dataclasses import dataclass
from functools import cache, cached_property

from harness.knowledge import type_family
from testkit.seed.ddl import Column, Table, View, parse

TABLES: tuple[Table, ...]
VIEWS: tuple[View, ...]
TABLES, VIEWS = parse()
TABLES_BY_NAME = {t.qualified: t for t in TABLES}
DATABASES = ("silver", "bronze")
"""In DSN order: silver (the modelled layer) is the client's default database."""


@dataclass(frozen=True)
class KeyPool:
    key: str
    owner: str
    """Qualified table whose sorting key this is; it holds every pool value exactly once."""
    size: int
    prefix: str | None
    """String values ``<prefix><n:05d>``; None for integer keys."""
    base: int = 0
    """First integer value (integer keys only)."""

    @cached_property
    def values(self) -> tuple[str | int, ...]:
        if self.prefix is None:
            return tuple(self.base + n for n in range(self.size))
        return tuple(f"{self.prefix}{n:05d}" for n in range(1, self.size + 1))


POOLS: tuple[KeyPool, ...] = (
    KeyPool("fc_code", "silver.sz_fc_master", 24, "FC"),
    KeyPool("employee_id", "silver.sz_employee", 150, "EMP"),
    KeyPool("shipment_id", "silver.sz_shipment", 240, "SHP"),
    KeyPool("trip_id", "silver.sz_trip", 90, "TRP"),
    KeyPool("vehicle_id", "silver.sz_vehicle", 45, "VEH"),
    KeyPool("driver_id", "silver.sz_driver", 45, "DRV"),
    KeyPool("customer_id", "silver.customer_master", 160, None, base=7_000_001),
    KeyPool("order_id", "silver.order_summary", 200, "ORD"),
    KeyPool("article_id", "silver.sz_article", 120, "ART"),
    KeyPool("shift_code", "silver.sz_employee_shift", 6, "SH"),
    KeyPool("category_id", "silver.sz_performance_categories", 8, None, base=1),
    KeyPool("member_id", "silver.sz_product_customers", 160, None, base=9_000_001),
)
POOLS_BY_KEY = {p.key: p for p in POOLS}

ALIASES = {
    "fccode": "fc_code",
    "shipmentid": "shipment_id",
    "tripid": "trip_id",
    "vehicleid": "vehicle_id",
    "driverid": "driver_id",
    "articleid": "article_id",
    "orderid": "order_id",
    "customerid": "customer_id",
}
"""Raw-layer spellings of pool keys: same values, names no rule can match."""


@dataclass(frozen=True)
class Relationship:
    table: str
    """Qualified child table."""
    column: str
    ref_table: str
    ref_column: str

    @property
    def subject(self) -> str:
        """The relationship artifact subject inference uses for this join."""
        return f"{self.table}.{self.column}->{self.ref_table}.{self.ref_column}"


def pool_for(table: Table, column: Column) -> KeyPool | None:
    """The pool a column draws from, if any (the owner's own key included)."""
    name = column.name
    if name in POOLS_BY_KEY:
        return POOLS_BY_KEY[name]
    if name in ALIASES:
        return POOLS_BY_KEY[ALIASES[name]]
    matches = [p for p in POOLS if name.endswith("_" + p.key)]
    return max(matches, key=lambda p: len(p.key)) if matches else None


def _compatible(column: Column, pool: KeyPool) -> bool:
    owner = TABLES_BY_NAME[pool.owner].column(pool.key)
    return type_family(column.type) == type_family(owner.type)


@cache
def relationships() -> tuple[Relationship, ...]:
    """Joins a name rule can find: columns named like a key or ending in ``_<key>``, of the
    key's type family (``sz_shipment.customer_id`` is a String copy of an Int64 key: the
    values match after a cast, but it is not a join as stored). Sorted by subject."""
    found = []
    for table in TABLES:
        for column in table.insertable:
            pool = pool_for(table, column)
            if pool is None or column.name in ALIASES or not _compatible(column, pool):
                continue
            if table.qualified == pool.owner and column.name == pool.key:
                continue
            found.append(Relationship(table.qualified, column.name, pool.owner, pool.key))
    return tuple(sorted(found, key=lambda r: r.subject))


@cache
def alias_joins() -> tuple[Relationship, ...]:
    """Raw-layer spellings of a key (``fccode`` for ``fc_code``): found by name, since join
    inference compares names regardless of naming style, and by the query log."""
    return tuple(
        sorted(
            (
                Relationship(table.qualified, column.name, pool.owner, pool.key)
                for table in TABLES
                for column in table.insertable
                if column.name in ALIASES
                and _compatible(column, pool := POOLS_BY_KEY[ALIASES[column.name]])
            ),
            key=lambda r: r.subject,
        )
    )
