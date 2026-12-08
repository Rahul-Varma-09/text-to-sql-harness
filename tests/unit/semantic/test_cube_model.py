"""P2.13: the semantic store compiled into Cube YAML. The starter model's output is a reviewed
snapshot; the rules the P2.12 spike set (FINAL on versioned tables, toBool on integer flags,
keys as dimensions) are checked one by one; the writer only touches files that change."""

from pathlib import Path
from typing import Any

import pytest
import yaml

from harness.core import (
    Aggregation,
    Cardinality,
    ColumnInfo,
    Dimension,
    DimensionType,
    Entity,
    FilterOp,
    InMemorySemanticStore,
    Join,
    JoinKey,
    Metric,
    MetricFilter,
    ObjectKind,
    ObjectRef,
    SemanticModel,
    SourceObject,
)
from harness.semantic import CubeModelWriter, YamlSemanticStore, generate, model_version
from testkit.catalogs import ingested_catalog
from testkit.seed import fake_tables
from testkit.snapshots import assert_snapshot

REPO = Path(__file__).resolve().parents[3]
SNAPSHOT = Path(__file__).parent / "snapshots" / "cube_model"
SEED = fake_tables(
    [
        "silver.sz_fc_master",
        "silver.sz_trip",
        "silver.sz_vehicle",
        "silver.sz_items",
        "silver.sz_shipment",
        "silver.order_summary",
        "silver.customer_master",
    ]
)
CH = {"dw_ch": "clickhouse"}


@pytest.fixture
async def writer(tmp_path: Path) -> CubeModelWriter:
    model = await YamlSemanticStore(REPO / "semantic" / "model").load()
    catalog = await ingested_catalog(SEED, engine="clickhouse")
    return CubeModelWriter(InMemorySemanticStore(model), catalog, tmp_path / "cube_model")


async def test_the_starter_model_matches_its_snapshot(
    writer: CubeModelWriter, request: pytest.FixtureRequest
) -> None:
    files, skipped = await writer.files()
    assert skipped == []
    assert sorted(files) == [
        "customers.yml",
        "fulfilment_centres.yml",
        "items.yml",
        "orders.yml",
        "shipments.yml",
        "trips.yml",
        "vehicles.yml",
    ]
    assert_snapshot(request, SNAPSHOT, files)


# ------------------------------------------------------------------ rules, one by one


def _table(label: str, columns: dict[str, str], engine: str = "MergeTree") -> SourceObject:
    namespace, _, name = label.partition(".")
    return SourceObject(
        ref=ObjectRef(namespace=namespace, name=name),
        kind=ObjectKind.TABLE,
        columns=tuple(
            ColumnInfo(name=c, native_type=t, nullable=False) for c, t in columns.items()
        ),
        engine=engine,
    )


def _cube(files: dict[str, str], name: str) -> dict[str, Any]:
    document = yaml.safe_load(files[f"{name}.yml"])
    (cube,) = document["cubes"]
    assert isinstance(cube, dict)
    return cube


def _member(cube: dict[str, Any], kind: str, name: str) -> dict[str, Any]:
    return next(m for m in cube[kind] if m["name"] == name)


ITEMS = Entity(
    name="items",
    source="dw_ch",
    table="silver.items",
    domain="sales",
    primary_key="item_id",
    dimensions=(
        Dimension(name="is_active", column="is_active", type=DimensionType.BOOLEAN),
        Dimension(name="is_flagged", column="flagged", type=DimensionType.BOOLEAN),
        Dimension(name="label", column="Label Text", type=DimensionType.STRING),
    ),
    metrics=(
        Metric(name="item_count", aggregation=Aggregation.COUNT, certified=True),
        Metric(
            name="big_items",
            aggregation=Aggregation.SUM,
            column="weight",
            filters=(
                MetricFilter(dimension="label", op=FilterOp.IN, values=("big", "o'size")),
                MetricFilter(dimension="is_active", op=FilterOp.EQUALS, values=(1,)),
                MetricFilter(dimension="label", op=FilterOp.CONTAINS, values=("50%_",)),
                MetricFilter(dimension="label", op=FilterOp.IS_SET),
            ),
            format="percent",
        ),
    ),
    joins=(
        Join(
            to="owners",
            keys=(JoinKey(column="owner_code", to_column="Owner Code"),),
            relationship=Cardinality.MANY_TO_ONE,
        ),
        Join(to="elsewhere", keys=(JoinKey(column="x", to_column="x"),)),
    ),
)
OWNERS = Entity(
    name="owners",
    source="dw_ch",
    table="silver.owners",
    domain="sales",
    primary_key="owner_id",
    dimensions=(Dimension(name="owner_id", column="owner_id", type=DimensionType.NUMBER),),
)
ELSEWHERE = Entity(
    name="elsewhere", source="pg", table="public.elsewhere", domain="sales", primary_key="x"
)
TABLES = {
    ("dw_ch", "silver.items"): _table(
        "silver.items",
        {
            "item_id": "Int64",
            "is_active": "UInt8",
            "flagged": "Bool",
            "Label Text": "String",
            "weight": "Float64",
            "owner_code": "String",
        },
        engine="ReplicatedReplacingMergeTree('/t/{shard}', '{replica}', updated_at)",
    ),
    ("dw_ch", "silver.owners"): _table(
        "silver.owners", {"owner_id": "UInt32", "Owner Code": "String"}
    ),
    ("pg", "public.elsewhere"): _table("public.elsewhere", {"x": "integer"}),
}


@pytest.fixture
def generated() -> dict[str, str]:
    model = SemanticModel(entities=(ITEMS, OWNERS, ELSEWHERE))
    files, _ = generate(model, TABLES, {"dw_ch": "clickhouse", "pg": "postgres"})
    return files


def test_versioned_tables_are_read_with_final(generated: dict[str, str]) -> None:
    assert _cube(generated, "items")["sql"] == "SELECT * FROM silver.items FINAL"
    owners = _cube(generated, "owners")
    assert owners["sql_table"] == "silver.owners"  # a plain MergeTree keeps no versions
    assert "sql" not in owners


def test_booleans_over_integer_flags_go_through_tobool(generated: dict[str, str]) -> None:
    items = _cube(generated, "items")
    assert _member(items, "dimensions", "is_active")["sql"] == "toBool({CUBE}.is_active)"
    assert _member(items, "dimensions", "is_flagged")["sql"] == "{CUBE}.flagged"  # already Bool
    assert _member(items, "dimensions", "label")["sql"] == "{CUBE}.`Label Text`"  # quoted


def test_keys_become_dimensions(generated: dict[str, str]) -> None:
    items, owners = _cube(generated, "items"), _cube(generated, "owners")
    key = _member(items, "dimensions", "item_id")
    assert (key["primary_key"], key["public"], key["type"]) == (True, False, "number")
    assert _member(owners, "dimensions", "owner_id") == {
        "name": "owner_id",
        "sql": "{CUBE}.owner_id",
        "type": "number",
        "primary_key": True,
        "public": True,  # a member as well as the key
    }
    joined = _member(owners, "dimensions", "owner_code")  # another cube joins on it
    assert (joined["sql"], joined["public"]) == ("{CUBE}.`Owner Code`", False)
    (join,) = items["joins"]  # the join to another source is left out: Cube can't do it
    assert join == {
        "name": "owners",
        "relationship": "many_to_one",
        "sql": "{CUBE}.owner_code = {owners.owner_code}",
    }


def test_measures_carry_filters_format_and_certification(generated: dict[str, str]) -> None:
    items = _cube(generated, "items")
    assert _member(items, "measures", "item_count") == {
        "name": "item_count",
        "type": "count",
        "meta": {"certified": True},
    }
    big = _member(items, "measures", "big_items")
    assert big["sql"] == "{CUBE}.weight"
    assert big["format"] == "percent"
    assert big["filters"] == [
        {"sql": "{CUBE}.`Label Text` IN ('big', 'o''size')"},
        {"sql": "{CUBE}.is_active = 1"},
        {"sql": "{CUBE}.`Label Text` LIKE '%50\\\\%\\\\_%'"},
        {"sql": "{CUBE}.`Label Text` IS NOT NULL"},
    ]


def test_the_domain_becomes_an_access_policy(generated: dict[str, str]) -> None:
    assert _cube(generated, "owners")["access_policy"] == [
        {"groups": ["all_domains", "domain_sales"], "member_level": {"includes": "*"}}
    ]


def test_postgres_cubes_skip_clickhouse_only_rules(generated: dict[str, str]) -> None:
    elsewhere = _cube(generated, "elsewhere")
    assert (elsewhere["data_source"], elsewhere["sql_table"]) == ("pg", "public.elsewhere")


def test_entities_that_cannot_be_served_are_reported() -> None:
    model = SemanticModel(entities=(ITEMS, OWNERS, ELSEWHERE))
    files, skipped = generate(
        model,
        {k: v for k, v in TABLES.items() if k[1] != "silver.owners"},
        {"dw_ch": "clickhouse", "pg": "mongodb"},
        invalid={"items": "doesn't validate: no column 'weight'"},
    )
    assert files == {}
    assert [(s.entity, s.reason) for s in skipped] == [
        ("elsewhere", "source 'pg' (mongodb) isn't served by Cube"),
        ("items", "doesn't validate: no column 'weight'"),
        ("owners", "silver.owners isn't in the catalog of 'dw_ch'"),
    ]


# ------------------------------------------------------------------ writing


async def test_writing_touches_only_what_changed(writer: CubeModelWriter) -> None:
    first = await writer.write()
    assert (len(first.written), first.removed, first.unchanged) == (7, (), 0)
    version = model_version(writer.directory)
    stray = writer.directory / "retired.yml"
    stray.write_text("cubes: []\n", encoding="utf-8")

    again = await writer.write()
    assert (again.written, again.removed, again.unchanged) == ((), ("retired.yml",), 7)
    assert model_version(writer.directory) == version

    store = writer._semantic
    vehicles = (await store.load()).entity("vehicles")
    assert vehicles is not None
    await store.put_entity(vehicles.model_copy(update={"description": "The fleet."}))
    changed = await writer.write()
    assert (changed.written, changed.unchanged) == (("vehicles.yml",), 6)
    assert "description: The fleet." in (writer.directory / "vehicles.yml").read_text()
    assert model_version(writer.directory) != version

    assert await store.delete_entity("vehicles")  # by hand: the API would refuse this
    gone = await writer.write()
    # trips still joins to vehicles, so it no longer validates and is left out as well
    assert gone.removed == ("trips.yml", "vehicles.yml")
    assert [s.entity for s in gone.skipped] == ["trips"]
    assert not (writer.directory / "vehicles.yml").exists()
    assert not list(writer.directory.glob(".*.tmp"))  # no temporary files left behind


async def test_an_entity_that_stops_validating_is_left_out(writer: CubeModelWriter) -> None:
    store = writer._semantic
    trips = (await store.load()).entity("trips")
    assert trips is not None
    await store.put_entity(trips.model_copy(update={"primary_key": "trip_uuid"}))  # by hand
    files, skipped = await writer.files()
    assert "trips.yml" not in files
    assert [s.entity for s in skipped] == ["trips"]
    assert "trip_uuid" in skipped[0].reason
    assert "joins" not in yaml.safe_load(files["shipments.yml"])["cubes"][0] or all(
        j["name"] != "trips" for j in yaml.safe_load(files["shipments.yml"])["cubes"][0]["joins"]
    )


def test_time_dimensions_on_text_are_parsed() -> None:
    """The warehouse keeps many dates as text: a time dimension on one parses it, per engine."""
    dimensions = (
        Dimension(name="shipped_on", column="shipped", type=DimensionType.TIME),
        Dimension(name="seen_at", column="seen", type=DimensionType.TIME),
    )
    model = SemanticModel(
        entities=(
            Entity(
                name="ch",
                source="dw_ch",
                table="silver.t",
                domain="sales",
                primary_key="x",
                dimensions=dimensions,
            ),
            Entity(
                name="pgt",
                source="pg",
                table="public.t",
                domain="sales",
                primary_key="x",
                dimensions=dimensions,
            ),
        )
    )
    columns = {"x": "Int64", "shipped": "Nullable(String)", "seen": "DateTime"}
    files, skipped = generate(
        model,
        {
            ("dw_ch", "silver.t"): _table("silver.t", columns),
            ("pg", "public.t"): _table(
                "public.t", {"x": "integer", "shipped": "text", "seen": "timestamp"}
            ),
        },
        {"dw_ch": "clickhouse", "pg": "postgres"},
    )
    assert skipped == []
    sql = {
        c["name"]: {d["name"]: d["sql"] for d in c["dimensions"]}
        for c in (_cube(files, "ch"), _cube(files, "pgt"))
    }
    assert sql["ch"]["shipped_on"] == "parseDateTimeBestEffortOrNull({CUBE}.shipped)"
    assert sql["ch"]["seen_at"] == "{CUBE}.seen"  # already a date: untouched
    assert sql["pgt"]["shipped_on"] == (
        "CASE WHEN {CUBE}.shipped ~ '^\\d{4}-\\d{2}-\\d{2}' "
        "THEN CAST({CUBE}.shipped AS timestamp) END"
    )
    assert sql["pgt"]["seen_at"] == "{CUBE}.seen"
