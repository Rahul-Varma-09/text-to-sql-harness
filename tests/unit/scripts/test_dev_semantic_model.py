"""scripts/dev_semantic_model.py: dev's semantic store generated from the catalog. On the seed's
silver layer it covers at least 90% of the objects ingestion keeps and 90% of each one's
columns, validates cleanly, keeps the starter's members and certifications, and re-running
changes nothing."""

import asyncio
import copy
from fnmatch import fnmatch
from pathlib import Path
from typing import Any

import pytest
import yaml

import dev_semantic_model as gen
from harness.config import read_env_file
from harness.core import (
    CatalogObject,
    CatalogSource,
    ColumnInfo,
    Entity,
    InMemoryCatalogStore,
    ObjectKind,
    ObjectRef,
    SemanticModel,
    SourceObject,
)
from harness.semantic import validate
from testkit.catalogs import NOW
from testkit.seed import TABLES, VIEWS
from testkit.semantic import STARTER_DIR

PLAN = yaml.safe_load(gen.PLAN_FILE.read_text())
REPO_ROOT = Path(__file__).resolve().parents[3]
EXCLUDED = read_env_file(REPO_ROOT / ".env.example")["INGEST_EXCLUDE_TABLES"].split(",")


def _kept(name: str) -> bool:
    """Ingestion keeps the object (INGEST_EXCLUDE_TABLES drops scratch and test copies)."""
    return not any(fnmatch(name, pattern) for pattern in EXCLUDED)


SILVER = [t for t in TABLES if t.database == PLAN["namespace"] and _kept(t.name)]
SILVER_VIEWS = [v for v in VIEWS if v.database == PLAN["namespace"] and _kept(v.name)]


def _starter() -> dict[str, dict[str, Any]]:
    return gen._read_entities(STARTER_DIR, PLAN["source"])


async def _catalog() -> InMemoryCatalogStore:
    """The seed's silver tables as introspection records them (no profiling: the unit tier's
    per-test time limit is short)."""
    catalog = InMemoryCatalogStore()
    await catalog.upsert_source(
        CatalogSource(
            source_id=PLAN["source"],
            engine="clickhouse",
            display_name=PLAN["source"],
            created_at=NOW,
            updated_at=NOW,
        )
    )
    for table in SILVER:
        columns = table.insertable
        await catalog.put_object(
            CatalogObject(
                object_id=table.qualified,
                source_id=PLAN["source"],
                object=SourceObject(
                    ref=ObjectRef(namespace=table.database, name=table.name),
                    kind=ObjectKind.TABLE,
                    columns=tuple(
                        ColumnInfo(name=c.name, native_type=c.type, nullable=False) for c in columns
                    ),
                    primary_key=table.primary_key,
                    engine=table.engine,
                ),
                object_hash=table.qualified,
                first_seen_run="seed",
                last_seen_run="seed",
            )
        )
    return catalog


@pytest.fixture(scope="module")
def seed() -> tuple[list[gen.CatalogTable], InMemoryCatalogStore]:
    catalog = asyncio.run(_catalog())
    objects = asyncio.run(catalog.list_objects(PLAN["source"]))
    return gen.catalog_tables(objects, PLAN["namespace"]), catalog


def test_the_plan_names_or_skips_every_silver_object_once() -> None:
    objects = {t.name for t in SILVER} | {v.name for v in SILVER_VIEWS}
    named, skipped = set(PLAN["entities"]), set(PLAN["skip"])
    assert named | skipped == objects
    assert not named & skipped
    names = [spec["entity"] for spec in PLAN["entities"].values()]
    assert len(names) == len(set(names))
    assert len(named) >= gen.COVERAGE_TARGET * len(objects)
    starter_tables = set(_starter())
    for table, spec in PLAN["entities"].items():
        assert table in starter_tables or spec.get("domain"), f"{table} has no domain"


def test_every_hub_is_a_planned_entity() -> None:
    names = {spec["entity"] for spec in PLAN["entities"].values()}
    assert set(PLAN["hubs"]) <= names
    assert set(PLAN["counts"]) <= names


async def test_the_seed_is_covered_and_validates(seed: tuple[list[gen.CatalogTable], Any]) -> None:
    tables, catalog = seed
    generated = gen.build(tables, _starter(), PLAN)
    assert len(generated.entities) == len([t for t in tables if t.name not in PLAN["skip"]])
    low = {t: s for t, s in generated.coverage.items() if s < gen.COVERAGE_TARGET}
    assert not low, f"under {gen.COVERAGE_TARGET:.0%} of columns: {low}"
    entities = tuple(Entity.model_validate(e) for e in generated.entities.values())
    model = SemanticModel(entities=entities)
    issues = await validate(model, catalog)
    assert [i for i in issues if i.severity == "error"] == []


async def test_starter_entities_keep_their_members_and_certifications(
    seed: tuple[list[gen.CatalogTable], Any],
) -> None:
    tables, _ = seed
    starter = _starter()
    generated = gen.build(tables, copy.deepcopy(starter), PLAN)
    for entity in starter.values():
        out = generated.entities[entity["name"]]
        assert out["metrics"][: len(entity["metrics"])] == entity["metrics"]
        assert out["dimensions"][: len(entity["dimensions"])] == entity["dimensions"]
        for join in entity.get("joins", []):
            assert join in out["joins"]


async def test_running_again_changes_nothing(seed: tuple[list[gen.CatalogTable], Any]) -> None:
    tables, _ = seed
    first = gen.build(tables, _starter(), PLAN)
    existing = {e["table"].split(".", 1)[1]: copy.deepcopy(e) for e in first.entities.values()}
    assert gen.build(tables, existing, PLAN).entities == first.entities


async def test_an_earlier_sum_of_a_date_is_removed_and_becomes_a_dimension(
    seed: tuple[list[gen.CatalogTable], Any],
) -> None:
    tables, _ = seed
    first = gen.build(tables, _starter(), PLAN)
    existing = {e["table"].split(".", 1)[1]: copy.deepcopy(e) for e in first.entities.values()}
    trips = existing["sz_trip"]
    sz_trip = next(t for t in tables if t.name == "sz_trip")
    families = sz_trip.families()
    dated = next(  # a date stored as a number, e.g. i_created_date
        c
        for c, _ in sz_trip.columns
        if families[c] in gen.NUMBER_FAMILIES and gen.DATE_CODED.search(gen.snake(c))
    )
    trips["dimensions"] = [d for d in trips["dimensions"] if d["column"] != dated]
    bad = {"name": gen.snake(dated), "aggregation": "sum", "column": dated, "certified": True}
    trips["metrics"].append(bad)  # what an earlier version generated, since certified

    again = gen.build(tables, existing, PLAN)
    assert again.removed == [f"trips.{gen.snake(dated)}"]
    rebuilt = again.entities["trips"]
    assert bad not in rebuilt["metrics"]
    (dimension,) = [d for d in rebuilt["dimensions"] if d["column"] == dated]
    assert (dimension["name"], dimension["type"]) == (gen.snake(dated), "number")
    assert "stored as a number" in dimension["description"]

    def members(entity: dict[str, Any]) -> set[str]:
        return {f"{m['name']}={m.get('column')}" for m in entity["dimensions"] + entity["metrics"]}

    assert members(rebuilt) == members(first.entities["trips"])  # as a fresh run makes it
    assert not gen.build(tables, existing, PLAN).removed  # done once


def test_a_table_the_plan_does_not_name_is_refused() -> None:
    table = gen.CatalogTable("sz_brand_new", ("id",), (("id", "String"),))
    with pytest.raises(ValueError, match="sz_brand_new"):
        gen.build([table], {}, PLAN)


@pytest.mark.parametrize(
    ("column", "native", "kind", "detail"),
    [
        ("is_present", "UInt8", "dimension", "boolean"),
        ("fc_code", "String", "dimension", "string"),
        ("pincode", "Int32", "dimension", "number"),
        ("log_date", "Date", "dimension", "time"),
        ("delivery_date", "String", "dimension", "time"),
        ("slot_time", "String", "dimension", "string"),
        ("hd_late_shipments", "Int32", "metric", "sum"),
        ("oospercentage", "Nullable(Float64)", "metric", "avg"),
        ("distinct_das", "Int32", "metric", "avg"),
        ("i_created_date", "Int32", "dimension", "number"),  # 20240131: a date, not a quantity
        ("i_slot_time", "Nullable(Int32)", "dimension", "number"),
        ("delivery_date_offline", "Int32", "dimension", "number"),
        ("delivery_time_online", "Int32", "dimension", "number"),
        ("da_full_time", "Int32", "metric", "sum"),  # full-time workers
        ("pup_on_time", "Int32", "metric", "sum"),
        ("hd_shipments_delivered_time_in_min", "Int32", "metric", "sum"),
        ("shipments_to_be_delivered_for_slot_date_t", "Int32", "metric", "sum"),
    ],
)
def test_columns_become_the_right_member(column: str, native: str, kind: str, detail: str) -> None:
    family = gen.CatalogTable("t", (), ((column, native),)).families()[column]
    if kind == "metric":
        assert gen.measures(column, family)
        assert gen.metric(column, "sz_fc_productivity")["aggregation"] == detail
    else:
        assert not gen.measures(column, family)
        member = gen.dimension(column, family)
        assert member is not None
        assert member["type"] == detail


def test_formats_follow_the_column() -> None:
    assert gen.metric("delivered_shipments_value", "t")["format"] == "currency"
    assert gen.metric("oospercentage", "t")["format"] == "percent"
    assert "format" not in gen.metric("hd_late_shipments", "t")


def test_numbers_in_settings_tables_are_averaged() -> None:
    assert gen.metric("incentive_amount", "sz_article_incentive_rules")["aggregation"] == "avg"


def test_arrays_are_left_out() -> None:
    assert gen.dimension("clusters", "other") is None


def test_it_refuses_to_write_into_the_starter_model() -> None:
    assert gen.main(["--out", str(STARTER_DIR), "--starter", str(STARTER_DIR)]) == 2


def test_abbreviations_are_spelled_out_in_generated_descriptions() -> None:
    words = PLAN["abbreviations"]
    assert gen.spoken("hd_delivered_shipments_volume", words) == (
        "home delivery delivered shipments volume"
    )
    assert gen.spoken("distinct_das", words) == "distinct delivery associates"
    assert (
        gen.metric("pup_delivered_shipments_value", "sz_fc_productivity", words)["description"]
        == "Total pick-up point delivered shipments value."
    )
    assert gen.metric("hd_volume", "t")["description"] == "Total hd volume."  # no plan, as is


async def test_an_earlier_description_is_re_worded_but_an_edited_one_is_kept(
    seed: tuple[list[gen.CatalogTable], Any],
) -> None:
    tables, _ = seed
    first = gen.build(tables, _starter(), PLAN)
    name, entity = next(
        (n, e)
        for n, e in first.entities.items()
        if sum(" delivery associate" in m.get("description", "") for m in e["metrics"]) >= 2
    )
    said = [m for m in entity["metrics"] if " delivery associate" in m.get("description", "")]
    earlier = copy.deepcopy(entity)
    for member in earlier["metrics"]:  # as a run without abbreviations wrote it
        if member in said:
            member["description"] = gen._descriptions(member, name, {})[0]  # type: ignore[index]
    edited = next(m for m in earlier["metrics"] if m["name"] == said[1]["name"])
    edited["description"] = "Written by a person."
    table = entity["table"].split(".", 1)[1]
    again = gen.build(tables, {**_starter(), table: earlier}, PLAN)
    by_name = {m["name"]: m for m in again.entities[name]["metrics"]}
    assert by_name[said[0]["name"]]["description"] == said[0]["description"]
    assert by_name[said[1]["name"]]["description"] == "Written by a person."
    assert sum(again.respelled) == len(said) - 1
    rerun = {**_starter(), table: copy.deepcopy(again.entities[name])}
    assert not sum(gen.build(tables, rerun, PLAN).respelled)  # done once
