"""The Cube model generator (P2.13): the semantic store compiled into Cube Core YAML in
``CUBE_MODEL_DIR``, one file per entity, rewritten after every saved semantic change and
certification. The files are never edited by hand; the semantic store is the source of truth.

The mapping, and the conditions the P2.12 spike set (spikes/cube/REPORT.md):

- entity -> cube on its source (``data_source: <source id>``); a ClickHouse table whose engine
  keeps row versions (ReplacingMergeTree and kin) is read with ``FINAL``, so unmerged versions
  are counted once (C2)
- the primary key and every column another cube joins on become dimensions (Cube needs the
  key to avoid double counting through joins); ones that aren't members are hidden
- dimensions keep their type; a boolean over a ClickHouse integer flag is read through
  ``toBool``, which parses the ``"true"``/``"false"`` Cube sends in filters (C3)
- metrics -> measures of the same aggregation, metric filters as measure filters in SQL,
  ``meta.certified`` carrying the Domain Head's certification
- joins -> Cube joins with the same relationship, within one source
- domain -> an access policy: the groups ``all_domains`` and ``domain_<domain>`` may use every
  member (the compiler, P3.5, puts a request in groups from its Principal)

An entity is left out, and reported, when it doesn't validate against the catalog, its table
isn't in the catalog, or Cube doesn't serve its source's engine.
"""

import hashlib
import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import NonNegativeInt

from harness.core import (
    Aggregation,
    CatalogStore,
    CoreModel,
    DimensionType,
    Entity,
    FilterOp,
    Metric,
    MetricFilter,
    ObjectRef,
    Scalar,
    SemanticModel,
    SemanticStore,
    SourceObject,
)
from harness.semantic.validate import errors, validate

CUBE_ENGINES = frozenset({"clickhouse", "postgres"})
"""Source engines Cube serves; the other engines keep their own compilers."""
ALL_DOMAINS_GROUP = "all_domains"
FILE_SUFFIX = ".yml"
HEADER = (
    "# Generated from the semantic store ({source}/{entity}.yaml) by harness.semantic.cube.\n"
    "# Do not edit: changes are overwritten. Edit the semantic store instead.\n"
)
VERSIONED_ENGINES = ("ReplacingMergeTree", "CollapsingMergeTree", "VersionedCollapsingMergeTree")
"""ClickHouse engines that keep several versions of a row until a merge: read with FINAL."""
_PLAIN_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TEXT_TYPE = re.compile(
    r"^(Nullable\()?(LowCardinality\()?(Nullable\()?"
    r"(String|FixedString.*|text|character varying.*|varchar.*)\)*$"
)
_INTEGER_TYPE = re.compile(r"^(Nullable\()?(U?Int\d+)\)?$")
_NUMERIC_TYPE = re.compile(r"^(Nullable\()?(U?Int\d+|Float\d+|Decimal.*)\)?$")
_OPERATORS: Mapping[FilterOp, str] = {
    FilterOp.EQUALS: "=",
    FilterOp.NOT_EQUALS: "!=",
    FilterOp.GT: ">",
    FilterOp.GTE: ">=",
    FilterOp.LT: "<",
    FilterOp.LTE: "<=",
}


def domain_group(domain: str) -> str:
    return f"domain_{domain}"


class SkippedEntity(CoreModel):
    entity: str
    reason: str


class CubeModelResult(CoreModel):
    written: tuple[str, ...]
    """Files created or changed."""
    removed: tuple[str, ...]
    """Files of entities no longer generated."""
    unchanged: NonNegativeInt
    skipped: tuple[SkippedEntity, ...]


# ------------------------------------------------------------------ SQL pieces


def _quote(identifier: str, engine: str) -> str:
    if _PLAIN_IDENTIFIER.match(identifier):
        return identifier
    if engine == "clickhouse":
        return "`" + identifier.replace("`", "\\`") + "`"
    return '"' + identifier.replace('"', '""') + '"'


def _column(column: str, engine: str) -> str:
    return f"{{CUBE}}.{_quote(column, engine)}"


def _literal(value: Scalar) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    return "'" + str(value).replace("\\", "\\\\").replace("'", "''") + "'"


def _filter_sql(condition: MetricFilter, entity: Entity, engine: str) -> str:
    dimension = entity.dimension(condition.dimension)
    if dimension is None:  # validation refuses this; guard the generator anyway
        raise ValueError(f"{entity.name}: no dimension {condition.dimension!r}")
    column = _column(dimension.column, engine)
    op, values = condition.op, condition.values
    if op in _OPERATORS:
        return f"{column} {_OPERATORS[op]} {_literal(values[0])}"
    if op in (FilterOp.IN, FilterOp.NOT_IN):
        listed = ", ".join(_literal(v) for v in values)
        return f"{column} {'NOT IN' if op is FilterOp.NOT_IN else 'IN'} ({listed})"
    if op is FilterOp.BETWEEN:
        return f"{column} BETWEEN {_literal(values[0])} AND {_literal(values[1])}"
    if op is FilterOp.CONTAINS:
        needle = str(values[0]).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return f"{column} LIKE {_literal(f'%{needle}%')}"
    if op is FilterOp.IS_SET:
        return f"{column} IS NOT NULL"
    return f"{column} IS NULL"


def _key_name(column: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9_]", "_", column.lower()).strip("_") or "key"
    if not base[0].isalpha():
        base = f"k_{base}"
    name = base if base not in taken else f"{base}_key"
    while name in taken:
        name += "_"
    return name


# ------------------------------------------------------------------ one cube


class _Cube:
    """The generated cube for an entity, with the dimension each key column is exposed as."""

    def __init__(self, entity: Entity, table: SourceObject, engine: str, key_columns: set[str]):
        self.entity = entity
        self.engine = engine
        self.table = table
        self._types = {c.name: c.native_type for c in table.columns}
        by_column = {d.column: d.name for d in entity.dimensions}
        taken = set(entity.members())
        self.hidden: dict[str, str] = {}  # column -> hidden dimension name
        for column in sorted({entity.primary_key, *key_columns}):
            if column not in by_column:
                name = _key_name(column, taken | set(self.hidden.values()))
                self.hidden[column] = name
        self.key_dimension = {**by_column, **self.hidden}
        """Column -> the dimension that exposes it (members first)."""

    def source_sql(self) -> dict[str, str]:
        label = f"{self.table.ref.namespace}.{self.table.ref.name}"
        quoted = ".".join(_quote(part, self.engine) for part in label.split("."))
        if self.engine == "clickhouse" and any(e in self.table.engine for e in VERSIONED_ENGINES):
            # model text, not run here; the table name comes from the catalog, quoted
            return {"sql": f"SELECT * FROM {quoted} FINAL"}  # noqa: S608
        return {"sql_table": quoted}

    def _dimension_sql(self, column: str, kind: DimensionType) -> str:
        sql = _column(column, self.engine)
        native = self._types.get(column, "")
        if (
            kind is DimensionType.BOOLEAN
            and self.engine == "clickhouse"
            and _INTEGER_TYPE.match(native)
        ):
            return f"toBool({sql})"
        if kind is DimensionType.TIME and _TEXT_TYPE.match(native):
            # dates stored as text: parsed, and a value that isn't a date reads as empty
            if self.engine == "clickhouse":
                return f"parseDateTimeBestEffortOrNull({sql})"
            return (
                f"CASE WHEN {sql} ~ '^\\d{{4}}-\\d{{2}}-\\d{{2}}' THEN CAST({sql} AS timestamp) END"
            )
        return sql

    def dimensions(self) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for d in self.entity.dimensions:
            spec: dict[str, Any] = {
                "name": d.name,
                "sql": self._dimension_sql(d.column, d.type),
                "type": d.type.value,
            }
            if d.column == self.entity.primary_key:
                spec["primary_key"] = True
                spec["public"] = True  # a member: Cube hides primary keys unless told otherwise
            if d.description:
                spec["description"] = d.description
            found.append(spec)
        for column, name in self.hidden.items():
            numeric = _NUMERIC_TYPE.match(self._types.get(column, ""))
            spec = {
                "name": name,
                "sql": _column(column, self.engine),
                "type": "number" if numeric else "string",
            }
            if column == self.entity.primary_key:
                spec["primary_key"] = True
            spec["public"] = False
            found.append(spec)
        return found

    def _measure(self, metric: Metric) -> dict[str, Any]:
        spec: dict[str, Any] = {"name": metric.name, "type": metric.aggregation.value}
        if metric.column is not None and metric.aggregation is not Aggregation.COUNT:
            spec["sql"] = _column(metric.column, self.engine)
        if metric.filters:
            spec["filters"] = [
                {"sql": _filter_sql(f, self.entity, self.engine)} for f in metric.filters
            ]
        if metric.format != "number":
            spec["format"] = metric.format
        if metric.description:
            spec["description"] = metric.description
        spec["meta"] = {"certified": metric.certified}
        return spec

    def measures(self) -> list[dict[str, Any]]:
        return [self._measure(m) for m in self.entity.metrics]


def _joins(cube: _Cube, cubes: Mapping[str, _Cube]) -> list[dict[str, Any]]:
    found = []
    for join in cube.entity.joins:
        target = cubes.get(join.to)
        if target is None or target.entity.source != cube.entity.source:
            continue  # not generated, or another source: Cube joins within one data source
        condition = " AND ".join(
            f"{_column(k.column, cube.engine)} = {{{join.to}.{target.key_dimension[k.to_column]}}}"
            for k in join.keys
        )
        found.append({"name": join.to, "relationship": join.relationship.value, "sql": condition})
    return found


def _cube_document(cube: _Cube, cubes: Mapping[str, _Cube]) -> dict[str, Any]:
    entity = cube.entity
    spec: dict[str, Any] = {"name": entity.name, "data_source": entity.source}
    spec.update(cube.source_sql())
    if entity.description:
        spec["description"] = entity.description
    spec["meta"] = {"source": entity.source, "domain": entity.domain}
    if joins := _joins(cube, cubes):
        spec["joins"] = joins
    spec["dimensions"] = cube.dimensions()
    if entity.metrics:
        spec["measures"] = cube.measures()
    spec["access_policy"] = [
        {
            "groups": [ALL_DOMAINS_GROUP, domain_group(entity.domain)],
            "member_level": {"includes": "*"},
        }
    ]
    return {"cubes": [spec]}


def render(document: dict[str, Any], entity: Entity) -> str:
    body = yaml.safe_dump(document, sort_keys=False, allow_unicode=True, width=100)
    return HEADER.format(source=entity.source, entity=entity.name) + body


def generate(
    model: SemanticModel,
    tables: Mapping[tuple[str, str], SourceObject],
    engines: Mapping[str, str],
    *,
    invalid: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], list[SkippedEntity]]:
    """``{file name: YAML}`` for every entity that can be served, and the ones left out.
    ``tables`` maps (source, ``namespace.name``) to the catalog's object; ``engines`` maps
    a source to its engine; ``invalid`` maps an entity to why it doesn't validate."""
    skipped: list[SkippedEntity] = []
    chosen: list[tuple[Entity, SourceObject, str]] = []
    for entity in sorted(model.entities, key=lambda e: e.name):
        engine = engines.get(entity.source)
        table = tables.get((entity.source, entity.table))
        reason = (invalid or {}).get(entity.name)
        if reason is None and engine not in CUBE_ENGINES:
            reason = f"source {entity.source!r} ({engine or 'not registered'}) isn't served by Cube"
        if reason is None and table is None:
            reason = f"{entity.table} isn't in the catalog of {entity.source!r}"
        if reason is not None or table is None or engine is None:
            skipped.append(SkippedEntity(entity=entity.name, reason=reason or "not servable"))
            continue
        chosen.append((entity, table, engine))
    names = {e.name for e, _, _ in chosen}
    incoming: dict[str, set[str]] = {}
    for entity, _, _ in chosen:
        for join in entity.joins:
            if join.to in names:
                incoming.setdefault(join.to, set()).update(k.to_column for k in join.keys)
    cubes = {
        entity.name: _Cube(entity, table, engine, incoming.get(entity.name, set()))
        for entity, table, engine in chosen
    }
    files = {
        f"{name}{FILE_SUFFIX}": render(_cube_document(cube, cubes), cube.entity)
        for name, cube in cubes.items()
    }
    return files, skipped


# ------------------------------------------------------------------ writing


def _write_atomic(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def model_version(directory: Path) -> str:
    """A hash of the generated files (what cube.js's schemaVersion computes, in Python)."""
    digest = hashlib.sha256()
    for path in sorted(directory.glob(f"*{FILE_SUFFIX}")):
        digest.update(path.name.encode())
        digest.update(path.read_bytes())
    return digest.hexdigest()


class CubeModelWriter:
    """Generates the Cube model from the semantic store and the catalog into ``directory``:
    changed files are replaced atomically, files of entities no longer generated removed."""

    def __init__(self, semantic: SemanticStore, catalog: CatalogStore, directory: Path) -> None:
        self._semantic = semantic
        self._catalog = catalog
        self.directory = directory

    async def files(self) -> tuple[dict[str, str], list[SkippedEntity]]:
        model = await self._semantic.load()
        engines = {s.source_id: s.engine for s in await self._catalog.list_sources()}
        tables: dict[tuple[str, str], SourceObject] = {}
        for entity in model.entities:
            namespace, _, name = entity.table.partition(".")
            found = await self._catalog.get_object(
                entity.source, ObjectRef(namespace=namespace, name=name)
            )
            if found is not None and found.removed_in_run is None:
                tables[entity.source, entity.table] = found.object
        invalid: dict[str, str] = {}
        for issue in errors(await validate(model, self._catalog)):
            if issue.entity is not None:
                invalid.setdefault(issue.entity, f"doesn't validate: {issue.message}")
        return generate(model, tables, engines, invalid=invalid)

    async def write(self) -> CubeModelResult:
        files, skipped = await self.files()
        self.directory.mkdir(parents=True, exist_ok=True)
        written: list[str] = []
        unchanged = 0
        for name, text in files.items():
            path = self.directory / name
            if path.exists() and path.read_text(encoding="utf-8") == text:
                unchanged += 1
                continue
            _write_atomic(path, text)
            written.append(name)
        removed: list[str] = []
        for path in sorted(self.directory.glob(f"*{FILE_SUFFIX}")):
            if path.name not in files:
                path.unlink()
                removed.append(path.name)
        return CubeModelResult(
            written=tuple(written),
            removed=tuple(removed),
            unchanged=unchanged,
            skipped=tuple(skipped),
        )


__all__ = [
    "ALL_DOMAINS_GROUP",
    "CUBE_ENGINES",
    "CubeModelResult",
    "CubeModelWriter",
    "SkippedEntity",
    "domain_group",
    "generate",
    "model_version",
]
