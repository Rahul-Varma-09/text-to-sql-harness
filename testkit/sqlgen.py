"""L2 SQL generation cases (P5.1): questions the semantic layer can't express, over the
starter model and a catalog of the seed's tables as ingestion would introspect them (their
ClickHouse types and engines, no rows), and what any good answer satisfies. The pruned schema
comes from the same in-memory card retrieval as the IR generation cases. ``make record``
refreshes their recordings."""

from dataclasses import dataclass, field
from datetime import UTC, datetime

from harness.config import RetrievalSettings, Settings
from harness.core import (
    CatalogObject,
    CatalogSource,
    CatalogStore,
    ColumnInfo,
    InMemoryCatalogStore,
    ObjectKind,
    ObjectRef,
    SemanticModel,
    SourceObject,
)
from harness.query import SqlSchema, SqlStatus, build_schema
from testkit.generation import TODAY, retrieval_for
from testkit.seed.schema import TABLES_BY_NAME

__all__ = ["CASES", "TODAY", "SqlCase", "schema_for", "seed_objects"]

NOW = datetime(2026, 12, 1, tzinfo=UTC)
SOURCE = "dw_ch"
ENGINES = {SOURCE: "clickhouse"}
MODELLED = (
    "silver.order_summary",
    "silver.customer_master",
    "silver.sz_shipment",
    "silver.sz_trip",
    "silver.sz_items",
    "silver.sz_fc_master",
    "silver.sz_vehicle",
)


@dataclass(frozen=True)
class SqlCase:
    question: str
    status: SqlStatus
    reads: frozenset[str] = field(default_factory=frozenset)
    """Tables a good query reads (lower case ``db.table``)."""
    limit: int | None = None
    """The literal LIMIT a good query ends with (the question's number)."""
    repairs: int = 0
    """Model turns after the first that the validator's findings take (P5.2)."""
    fixes: frozenset[str] = field(default_factory=frozenset)
    """Code fixes the final statement needs (P5.2)."""


CASES = [
    SqlCase(
        "List the 20 most recent orders with their customer names",
        SqlStatus.OK,
        frozenset({"silver.order_summary", "silver.customer_master"}),
        limit=20,
    ),
    SqlCase(
        "Rank customers by revenue within each city and show the top 3 in each",
        SqlStatus.OK,
        # customer_master carries lifetime revenue (total_revenue): no join to orders needed
        frozenset({"silver.customer_master"}),
    ),
    SqlCase("List each delivery associate with the date they were hired", SqlStatus.CANNOT_ANSWER),
    SqlCase(
        "Show the line items and quantities of the 10 latest orders",
        SqlStatus.OK,
        frozenset({"silver.order_summary", "silver.sz_items"}),
        repairs=1,
        fixes=frozenset({"final"}),
    ),
]


async def seed_objects(
    names: tuple[str, ...] = MODELLED, catalog: CatalogStore | None = None
) -> CatalogStore:
    """A catalog (a new in-memory one by default) holding the seed tables' objects as
    introspection reports them: ClickHouse column types and engines, no profiles."""
    catalog = catalog or InMemoryCatalogStore()
    await catalog.upsert_source(
        CatalogSource(
            source_id=SOURCE,
            engine="clickhouse",
            display_name="Warehouse",
            created_at=NOW,
            updated_at=NOW,
        )
    )
    for name in names:
        table = TABLES_BY_NAME[name]
        obj = SourceObject(
            ref=ObjectRef(namespace=table.database, name=table.name),
            kind=ObjectKind.TABLE,
            columns=tuple(
                ColumnInfo(name=c.name, native_type=c.type, nullable=c.nullable)
                for c in table.insertable
            ),
            primary_key=table.primary_key,
            engine=table.engine,
        )
        await catalog.put_object(
            CatalogObject(
                object_id=f"o-{name}",
                source_id=SOURCE,
                object=obj,
                object_hash=name,
                first_seen_run="r-seed",
                last_seen_run="r-seed",
            )
        )
    return catalog


async def schema_for(
    question: str, settings: Settings | RetrievalSettings
) -> tuple[SemanticModel, SqlSchema | None]:
    """The pruned schema L2 would show the model for ``question``."""
    retrieval_settings = settings.retrieval if isinstance(settings, Settings) else settings
    query = settings.query if isinstance(settings, Settings) else None
    model, retrieval = await retrieval_for(question, retrieval_settings)
    schema = await build_schema(
        retrieval,
        model,
        await seed_objects(),
        engines=ENGINES,
        max_tables=query.l2_schema_max_tables if query else 6,
        max_columns=query.l2_schema_max_columns if query else 40,
    )
    return model, schema
