"""Generate dev's semantic store from the ingested catalog: one entity per silver object, with
(nearly) every column as a dimension or a metric. Dev only: the starter model in
``semantic/model`` stays small, because the tests and the golden-set recordings read it.

    ENV_FILE=.env uv run python scripts/dev_semantic_model.py --out .data/semantic_model

Then point dev at it (``SEMANTIC_STORE_DIR=.data/semantic_model`` in ``.env``) and restart the
API, which regenerates the Cube model. Domain Heads certify the new metrics in the app.

- **Which objects**: every object of ``scripts/dev_semantic_model.yaml``'s source and
  namespace, named by its ``entities`` map; ``skip`` lists exact copies of other objects. An
  object the plan doesn't name is an error, so a new table can't slip in unnamed.
- **Columns**: a number that measures becomes a metric, summed, or averaged when it is a
  level, rate, price or setting (``distinct_das``, ``oos_percentage``, everything in a rule or
  config table). Other numbers (ids, codes, years, flags, and dates or times stored as numbers
  such as ``i_created_date`` = 20240131) and every other column become dimensions: dates and
  text holding dates are time dimensions; ``is_*`` flags are booleans.
  Arrays are left out (Cube can't slice by them). Each entity gets a row count.
- **Joins**: to the ``hubs`` (fulfilment centres, shipments, trips, vehicles, employees,
  articles) when the table carries the hub's key with the same type.
- **Abbreviations**: the plan's ``abbreviations`` are spelled out in the descriptions the
  generator writes ("Total home delivery delivered shipments volume" for
  ``hd_delivered_shipments_volume``), so plain-word questions find them.
- **Re-running keeps what is there**: an entity already in ``--out`` (or else in the starter
  model) keeps every member as it is, certification and edits included; only columns no member
  covers yet are added, and a description still exactly as an earlier run generated it is
  re-worded with the abbreviations spelled out (edited ones are kept). The one exception: a
  sum or average of a date or time stored as a number (an earlier version made those) is
  removed, certified or not, and the column becomes a dimension; the run lists what it
  removed.

Writes the files, then validates the store against the catalog and prints coverage.
"""

import argparse
import asyncio
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

import harness.semantic
from harness.config import load_settings
from harness.core import CatalogObject
from harness.knowledge import type_family
from harness.semantic import VOCABULARY_FILE, YamlSemanticStore

PLAN_FILE = Path(__file__).with_suffix(".yaml")
STARTER_DIR = Path("semantic/model")
COVERAGE_TARGET = 0.9

Entity = dict[str, Any]

LABEL_NUMBER = re.compile(
    r"(^|_)(id|ids|code|no|pincode|year|month|day|cycle|sequence|complexity)$"
    r"|^(createddate|createdtime|updateddate|updatedtime|updatedmonth|created_date|created_time"
    r"|updated_date|updated_time|activity_time|nonworkinghour|non_working_hour|effective_from"
    r"|effective_till|value|orm_order|feedback_month|grace_period|start_day_of_month"
    r"|end_day_of_month|shipment_delivery_threshold_day|cycle_threshold|threshold"
    r"|leave_threshold_days|default_leave_threshold_days|min_days|max_days|first_pincode"
    r"|last_pincode)$"
)
"""Numbers that identify or label a row rather than measure it."""
FLAG = re.compile(r"^(is_|has_|on_)|_flag$|^on_penality$|^is[a-z]")
AVERAGED = re.compile(
    r"avg|average|percentage|perc$|_perc_|rating_value|distance|tenure|time_since_last|frequency"
    r"|_per_|per_day|threshold|limit|capping|_cap$|latitude|longitude|price|mrp|weight|length"
    r"|width|height|hours|cycle_time|distinct|no_of_vehicles|trips_per"
)
"""Levels, rates and prices: their sum means nothing, their average does."""
SETTINGS_TABLE = re.compile(r"rule|config|threshold|badge$|override|period|categories")
"""Tables of settings: every number in them is averaged."""
CURRENCY = re.compile(
    r"value|amount|price|mrp|incentive|penalty|charges|sales|cart_total|invoice|fee|discount"
    r"|revenue"
)
PERCENT = re.compile(r"percentage|perc$")
TEXT_DATE = re.compile(r"(date|_ts|ts)$|^(createdts|updatedts|closedts)$|date_|timestamp")
CLOCK_TIME = re.compile(r"(^|_)time$|^createtime$|time_[a-z]+$")
"""Text holding a time of day (``10:30``), not a date: a string dimension."""
DATE_CODED = re.compile(
    r"(?<!full)(?<!part)(?<!_on)(?<!cycle)(^|_)(date|time)(_(online|offline))?$"
)
"""A number that is a date or a time of day (``i_created_date`` = 20240131, ``i_slot_time`` =
1430): a label, never summed. Not ``full_time`` / ``part_time`` (kinds of worker), ``on_time``
(a count) or ``cycle_time`` (a duration)."""
MEASURES = {"sum", "avg", "min", "max"}
NUMBER_FAMILIES = {"int", "decimal", "float"}


@dataclass(frozen=True)
class CatalogTable:
    """What the generator needs of one catalog object."""

    name: str
    primary_key: tuple[str, ...]
    columns: tuple[tuple[str, str], ...]
    """(name, native type), in table order."""

    def families(self) -> dict[str, str]:
        return {name: type_family(native).value for name, native in self.columns}


@dataclass
class Generated:
    entities: dict[str, Entity] = field(default_factory=dict)
    """Entity name -> its file's content."""
    coverage: dict[str, float] = field(default_factory=dict)
    """Table -> share of its columns some member reads."""
    removed: list[str] = field(default_factory=list)
    """``entity.metric`` of each date-or-time sum removed from an existing entity."""
    respelled: list[int] = field(default_factory=list)
    """Per existing entity, how many generated descriptions now spell abbreviations out."""


def snake(name: str) -> str:
    text = re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", name).lower()
    text = re.sub(r"[^a-z0-9_]", "_", text).strip("_")
    return text if re.match(r"^[a-z]", text) else f"c_{text}"


def _words(name: str) -> str:
    return snake(name).replace("_", " ")


def spoken(name: str, abbreviations: Mapping[str, str]) -> str:
    """``hd_delivered_shipments_volume`` -> ``home delivery delivered shipments volume``: the
    words of a name with the plan's ``abbreviations`` spelled out, so a question in plain
    words ("home delivery", "delivery associates") finds the member."""
    return " ".join(abbreviations.get(w, w) for w in snake(name).split("_") if w)


def _descriptions(
    member: Mapping[str, Any], entity: str, abbreviations: Mapping[str, str]
) -> tuple[str, str] | None:
    """(as an earlier run wrote it, as this run writes it) for the description the generator
    gives ``member``; None when it gives none."""
    column = member.get("column") or ""
    plain, said = _words(column), spoken(column, abbreviations)
    if "aggregation" in member:
        if member["aggregation"] == "count" and not member.get("filters"):
            return f"Number of {_words(entity)}.", f"Number of {spoken(entity, abbreviations)}."
        word = {"sum": "Total", "avg": "Average"}.get(member["aggregation"])
        return (f"{word} {plain}.", f"{word} {said}.") if word and column else None
    for tail in (" (a date or time stored as a number).", " (stored as text)."):
        if member.get("description", "").endswith(tail):
            return plain.capitalize() + tail, said.capitalize() + tail
    return None


def respell(entity: Entity, abbreviations: Mapping[str, str]) -> int:
    """Re-word the descriptions an earlier run generated with the abbreviations spelled out;
    a description anyone edited is kept. Returns how many changed."""
    changed = 0
    for member in [*entity.get("metrics", []), *entity.get("dimensions", [])]:
        pair = _descriptions(member, entity["name"], abbreviations)
        if pair and member.get("description") == pair[0] and pair[0] != pair[1]:
            member["description"] = pair[1]
            changed += 1
    return changed


def dimension(
    column: str, family: str, abbreviations: Mapping[str, str] | None = None
) -> Entity | None:
    name = snake(column)
    if family == "other":
        return None
    if family in {"date", "datetime"}:
        return {"name": name, "column": column, "type": "time"}
    if family in {"int", "bool"} and FLAG.search(name):
        return {"name": name, "column": column, "type": "boolean"}
    if family in NUMBER_FAMILIES and DATE_CODED.search(name):
        return {
            "name": name,
            "column": column,
            "type": "number",
            "description": (
                f"{spoken(column, abbreviations or {}).capitalize()}"
                " (a date or time stored as a number)."
            ),
        }
    if family in NUMBER_FAMILIES:
        return {"name": name, "column": column, "type": "number"}
    if family == "string" and TEXT_DATE.search(name) and not CLOCK_TIME.search(name):
        return {
            "name": name,
            "column": column,
            "type": "time",
            "description": f"{spoken(column, abbreviations or {}).capitalize()} (stored as text).",
        }
    return {"name": name, "column": column, "type": "string"}


def measures(column: str, family: str) -> bool:
    name = snake(column)
    return (
        family in NUMBER_FAMILIES
        and not LABEL_NUMBER.search(name)
        and not FLAG.search(name)
        and not DATE_CODED.search(name)
    )


def date_coded_measure(member: Mapping[str, Any]) -> bool:
    """A metric that sums or averages a date or time stored as a number: meaningless."""
    column = member.get("column")
    return (
        member.get("aggregation") in MEASURES
        and isinstance(column, str)
        and bool(DATE_CODED.search(snake(column)))
    )


def metric(column: str, table: str, abbreviations: Mapping[str, str] | None = None) -> Entity:
    name = snake(column)
    averaged = bool(AVERAGED.search(name) or SETTINGS_TABLE.search(table))
    found: Entity = {
        "name": name,
        "aggregation": "avg" if averaged else "sum",
        "column": column,
        "description": f"{'Average' if averaged else 'Total'} "
        f"{spoken(column, abbreviations or {})}.",
    }
    if PERCENT.search(name):
        found["format"] = "percent"
    elif CURRENCY.search(name):
        found["format"] = "currency"
    return found


def _count(spec: Mapping[str, Any]) -> Entity:
    op = spec.get("op", "equals")
    condition: Entity = {"dimension": spec["dimension"], "op": op}
    if op not in {"is_set", "is_not_set"}:
        condition["values"] = list(spec.get("values", [1]))
    return {
        "name": spec["name"],
        "aggregation": "count",
        "filters": [condition],
        "description": spec["description"],
    }


def _new_entity(table: CatalogTable, spec: Mapping[str, Any], plan: Mapping[str, Any]) -> Entity:
    entity: Entity = {
        "name": spec["entity"],
        "source": plan["source"],
        "table": f"{plan['namespace']}.{table.name}",
        "domain": spec["domain"],
        "primary_key": (table.primary_key or (table.columns[0][0],))[0],
        "description": spec.get("description", ""),
    }
    if spec.get("synonyms"):
        entity["synonyms"] = list(spec["synonyms"])
    return entity


def build_entity(
    table: CatalogTable,
    existing: Entity | None,
    plan: Mapping[str, Any],
    families: Mapping[str, Mapping[str, str]],
    removed: list[str] | None = None,
    respelled: list[int] | None = None,
) -> tuple[Entity, float]:
    """``table``'s entity: ``existing`` (kept as it is, but for date-or-time sums, which are
    dropped and named in ``removed``) plus a member for every column no member reads yet, the
    plan's counts and joins to the hubs. Returns it and its coverage."""
    spec = plan["entities"][table.name]
    abbreviations: Mapping[str, str] = plan.get("abbreviations", {})
    entity = existing or _new_entity(table, spec, plan)
    name = entity["name"]
    if existing is not None:
        changed = respell(entity, abbreviations)
        if respelled is not None:
            respelled.append(changed)
    entity["dimensions"] = list(entity.get("dimensions", []))
    kept = [m for m in entity.get("metrics", []) if not date_coded_measure(m)]
    if removed is not None:
        removed.extend(f"{name}.{m['name']}" for m in entity.get("metrics", []) if m not in kept)
    entity["metrics"] = kept
    first_new_metric = 0 if existing is None else len(entity["metrics"])
    taken = {m["name"] for m in entity["dimensions"] + entity["metrics"]}
    covered = {m.get("column") for m in entity["dimensions"] + entity["metrics"]}
    if not any(m["aggregation"] == "count" and not m.get("filters") for m in entity["metrics"]):
        count = f"{name}_count" if not name.endswith("_count") else f"{name}_rows"
        # a new entity's count comes first; an existing entity's own members stay first
        entity["metrics"].insert(
            first_new_metric,
            {
                "name": count,
                "aggregation": "count",
                "description": f"Number of {spoken(name, abbreviations)}.",
            },
        )
        taken.add(count)
    own = families[table.name]
    for column, _ in table.columns:
        if column in covered:
            continue
        if measures(column, own[column]):
            member, bucket = metric(column, table.name, abbreviations), "metrics"
            suffix = "_value"
        else:
            found = dimension(column, own[column], abbreviations)
            if found is None:
                continue
            member, bucket, suffix = found, "dimensions", "_dim"
        while member["name"] in taken:
            member["name"] += suffix
        taken.add(member["name"])
        entity[bucket].append(member)
        covered.add(column)
    for spec_count in plan.get("counts", {}).get(name, []):
        if spec_count["name"] not in taken:
            entity["metrics"].append(_count(spec_count))
            taken.add(spec_count["name"])
    _join_hubs(entity, table, plan, families)
    reads = sum(1 for column, _ in table.columns if column in covered)
    return entity, reads / len(table.columns)


def _join_hubs(
    entity: Entity,
    table: CatalogTable,
    plan: Mapping[str, Any],
    families: Mapping[str, Mapping[str, str]],
) -> None:
    joins = list(entity.get("joins", []))
    targets = {j["to"] for j in joins}
    tables: dict[str, str] = {spec["entity"]: t for t, spec in plan["entities"].items()}
    own = families[table.name]
    for hub, spec in plan["hubs"].items():
        hub_table = tables.get(hub, "")
        if hub == entity["name"] or hub in targets or hub_table not in families:
            continue
        wanted = families[hub_table].get(spec["key"])
        column = next((c for c in spec["columns"] if c in own and own[c] == wanted), None)
        if column is None:
            continue
        join: Entity = {"to": hub, "keys": [{"column": column, "to_column": spec["key"]}]}
        if column == entity["primary_key"] and len(table.primary_key) <= 1:
            join["relationship"] = "one_to_one"
        joins.append(join)
    if joins:
        entity["joins"] = joins


def build(
    tables: Sequence[CatalogTable], existing: Mapping[str, Entity], plan: Mapping[str, Any]
) -> Generated:
    """Every planned table's entity. ``existing`` maps table name -> its current entity."""
    named, skipped = set(plan["entities"]), set(plan.get("skip", {}))
    if unplanned := sorted({t.name for t in tables} - named - skipped):
        raise ValueError(f"tables the plan neither names nor skips: {', '.join(unplanned)}")
    families = {t.name: t.families() for t in tables}
    result = Generated()
    for table in tables:
        if table.name in skipped:
            continue
        entity, share = build_entity(
            table, existing.get(table.name), plan, families, result.removed, result.respelled
        )
        result.entities[entity["name"]] = entity
        result.coverage[table.name] = share
    return result


def _read_entities(directory: Path, source: str) -> dict[str, Entity]:
    """Table name -> entity, for the entity files under ``directory/source``."""
    found: dict[str, Entity] = {}
    for path in sorted((directory / source).glob("*.yaml")):
        entity = yaml.safe_load(path.read_text())
        found[entity["table"].split(".", 1)[1]] = entity
    return found


def catalog_tables(objects: Sequence[CatalogObject], namespace: str) -> list[CatalogTable]:
    """The catalog's live objects in ``namespace``, as the generator reads them."""
    return [
        CatalogTable(
            name=o.object.ref.name,
            primary_key=tuple(o.object.primary_key),
            columns=tuple((c.name, c.native_type) for c in o.object.columns),
        )
        for o in objects
        if o.object.ref.namespace == namespace
    ]


async def _catalog_tables(plan: Mapping[str, Any]) -> list[CatalogTable]:
    from app.stores import build_stores  # the app layer, only for the CLI

    stores = build_stores(load_settings())
    await stores.open()
    try:
        objects = await stores.catalog.list_objects(plan["source"])
    finally:
        await stores.close()
    return catalog_tables(objects, plan["namespace"])


async def _validate(out: Path) -> int:
    from app.stores import build_stores

    stores = build_stores(load_settings())
    await stores.open()
    try:
        # the function, not the like-named submodule the boundary check refuses
        issues = await harness.semantic.validate(
            await YamlSemanticStore(out).load(), stores.catalog
        )
    finally:
        await stores.close()
    for issue in issues:
        print(f"{issue.severity}: {issue.entity}.{issue.member or ''} {issue.message}")
    return sum(1 for i in issues if i.severity == "error")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, required=True, help="dev semantic store directory")
    parser.add_argument("--plan", type=Path, default=PLAN_FILE)
    parser.add_argument("--starter", type=Path, default=STARTER_DIR)
    args = parser.parse_args(argv)
    if args.out.resolve() == args.starter.resolve():
        print(f"refusing to write into the starter model ({args.starter}): the tests read it")
        return 2
    plan = yaml.safe_load(args.plan.read_text())
    tables = asyncio.run(_catalog_tables(plan))
    existing = {
        **_read_entities(args.starter, plan["source"]),
        **_read_entities(args.out, plan["source"]),
    }
    generated = build(tables, existing, plan)
    (args.out / plan["source"]).mkdir(parents=True, exist_ok=True)
    if not (args.out / VOCABULARY_FILE).exists() and (args.starter / VOCABULARY_FILE).exists():
        (args.out / VOCABULARY_FILE).write_text((args.starter / VOCABULARY_FILE).read_text())
    for name, entity in generated.entities.items():
        text = yaml.safe_dump(entity, sort_keys=False, allow_unicode=True, width=100)
        (args.out / plan["source"] / f"{name}.yaml").write_text(text)
    if generated.removed:
        print(
            f"removed {len(generated.removed)} sums of dates or times stored as numbers "
            f"(their columns are dimensions now): {', '.join(generated.removed)}"
        )
    if respelled := sum(generated.respelled):
        print(f"re-worded {respelled} generated descriptions to spell abbreviations out")
    low = {t: s for t, s in generated.coverage.items() if s < COVERAGE_TARGET}
    metrics = sum(len(e["metrics"]) for e in generated.entities.values())
    dimensions = sum(len(e["dimensions"]) for e in generated.entities.values())
    print(
        f"{len(generated.entities)} of {len(tables)} objects "
        f"({len(generated.entities) / len(tables):.0%}); {metrics} metrics, "
        f"{dimensions} dimensions; under {COVERAGE_TARGET:.0%} of columns: "
        f"{', '.join(sorted(low)) or 'none'}"
    )
    return 1 if asyncio.run(_validate(args.out)) else 0


if __name__ == "__main__":
    sys.exit(main())
