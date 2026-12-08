"""Checking the semantic model against what ingestion knows about the sources.

**Errors** make a model unusable and block a save: an unregistered source, a table or column
the catalog doesn't have, a type that doesn't fit (a time dimension on a number column, a sum
over strings), a metric filter on an unknown dimension, and broken joins (an unknown target,
another source, missing columns, mismatched types, or a join a reviewer rejected), unknown
vocabulary references and terms that mean two things.

**Warnings** are worth a look but don't block: a join no inferred relationship supports, a
column on an object the source has since dropped.

A time dimension may read a text column: the warehouse stores many dates as text, and the
generated Cube model parses them (a value that isn't a date reads as empty).
"""

from collections import defaultdict
from collections.abc import Iterable
from typing import Literal

from harness.core import (
    NUMERIC_AGGREGATIONS,
    ArtifactStatus,
    CatalogObject,
    CatalogStore,
    CoreModel,
    DimensionType,
    Entity,
    SemanticModel,
)
from harness.knowledge import type_family

RELATIONSHIP_KIND = "relationship"
TIME_FAMILIES = frozenset({"date", "datetime"})
TEXT_FAMILIES = frozenset({"string"})
"""A time dimension may read text holding dates; the generated model parses it."""
NUMBER_FAMILIES = frozenset({"int", "decimal", "float"})
BOOLEAN_FAMILIES = frozenset({"bool", "int"})


class Issue(CoreModel):
    """Frozen and hashable, so issues compare across validations."""

    severity: Literal["error", "warning"]
    code: str
    entity: str | None = None
    member: str | None = None
    message: str


def errors(issues: Iterable[Issue]) -> list[Issue]:
    return [i for i in issues if i.severity == "error"]


class _Source:
    """What the catalog knows about one source."""

    def __init__(
        self, objects: Iterable[CatalogObject], joins: dict[frozenset[str], ArtifactStatus]
    ):
        self.columns = {
            f"{o.object.ref.namespace}.{o.object.ref.name}": {
                c.name: c.native_type for c in o.object.columns
            }
            for o in objects
        }
        self.joins = joins

    def family(self, table: str, column: str) -> str | None:
        native = self.columns.get(table, {}).get(column)
        return type_family(native).value if native is not None else None


async def _sources(model: SemanticModel, catalog: CatalogStore) -> dict[str, _Source | None]:
    found: dict[str, _Source | None] = {}
    for source_id in sorted({e.source for e in model.entities}):
        if await catalog.get_source(source_id) is None:
            found[source_id] = None
            continue
        joins: dict[frozenset[str], ArtifactStatus] = {}
        for artifact in await catalog.list_artifacts(source_id, kind=RELATIONSHIP_KIND):
            child, _, parent = artifact.subject.partition("->")
            joins[frozenset({child, parent})] = artifact.status
        found[source_id] = _Source(await catalog.list_objects(source_id), joins)
    return found


def _check_entity(
    entity: Entity, model: SemanticModel, sources: dict[str, _Source | None]
) -> list[Issue]:
    issues: list[Issue] = []

    def add(
        severity: Literal["error", "warning"], code: str, message: str, member: str | None = None
    ) -> None:
        issues.append(
            Issue(severity=severity, code=code, entity=entity.name, member=member, message=message)
        )

    source = sources.get(entity.source)
    if source is None:
        add("error", "unknown_source", f"source {entity.source!r} is not registered")
        return issues
    if entity.table not in source.columns:
        add("error", "unknown_table", f"{entity.source} has no object {entity.table}")
        return issues
    columns = source.columns[entity.table]

    def column(name: str, member: str | None, what: str) -> str | None:
        if name not in columns:
            add("error", "unknown_column", f"{what}: {entity.table} has no column {name!r}", member)
            return None
        return source.family(entity.table, name)

    column(entity.primary_key, None, "primary key")
    for dimension in entity.dimensions:
        family = column(dimension.column, dimension.name, f"dimension {dimension.name}")
        if family is None:
            continue
        fits = {
            DimensionType.TIME: family in TIME_FAMILIES | TEXT_FAMILIES,
            DimensionType.NUMBER: family in NUMBER_FAMILIES,
            DimensionType.BOOLEAN: family in BOOLEAN_FAMILIES,
            DimensionType.STRING: True,
        }[dimension.type]
        if not fits:
            add(
                "error",
                "type_mismatch",
                f"dimension {dimension.name} is {dimension.type.value} but {dimension.column} "
                f"is {columns[dimension.column]}",
                dimension.name,
            )
    for metric in entity.metrics:
        if metric.column is not None:
            family = column(metric.column, metric.name, f"metric {metric.name}")
            if (
                family is not None
                and metric.aggregation in NUMERIC_AGGREGATIONS
                and family not in NUMBER_FAMILIES
            ):
                add(
                    "error",
                    "type_mismatch",
                    f"metric {metric.name}: {metric.aggregation.value} needs a number, "
                    f"{metric.column} is {columns[metric.column]}",
                    metric.name,
                )
        for metric_filter in metric.filters:
            if entity.dimension(metric_filter.dimension) is None:
                add(
                    "error",
                    "unknown_dimension",
                    f"metric {metric.name} filters on {metric_filter.dimension!r}, "
                    f"not a dimension of {entity.name}",
                    metric.name,
                )
    for join in entity.joins:
        target = model.entity(join.to)
        if target is None:
            add("error", "broken_join", f"joins {join.to!r}, which is not an entity")
            continue
        if target.source != entity.source:
            add(
                "error",
                "broken_join",
                f"joins {join.to} on another source ({target.source}); "
                "cross-source joins aren't supported",
            )
            continue
        target_columns = source.columns.get(target.table)
        if target_columns is None:
            continue  # reported on the target entity itself
        for key in join.keys:
            mine = columns.get(key.column)
            theirs = target_columns.get(key.to_column)
            if mine is None or theirs is None:
                missing = [f"{entity.table}.{key.column}"] if mine is None else []
                missing += [f"{target.table}.{key.to_column}"] if theirs is None else []
                add("error", "broken_join", f"join to {join.to}: no column {' or '.join(missing)}")
                continue
            if type_family(mine) != type_family(theirs):
                add(
                    "error",
                    "broken_join",
                    f"join to {join.to}: {key.column} is {mine} but {key.to_column} is {theirs}",
                )
                continue
            pair = frozenset({f"{entity.table}.{key.column}", f"{target.table}.{key.to_column}"})
            status = source.joins.get(pair)
            if status is ArtifactStatus.REJECTED:
                add(
                    "error",
                    "broken_join",
                    f"join to {join.to} on {key.column}: a reviewer rejected this join",
                )
            elif status is None or status is ArtifactStatus.HIDDEN:
                add(
                    "warning",
                    "unsupported_join",
                    f"join to {join.to} on {key.column} = {key.to_column}: "
                    "no inferred relationship supports it",
                )
    return issues


def _check_names(model: SemanticModel) -> list[Issue]:
    issues: list[Issue] = []
    names = [e.name for e in model.entities]
    for name in sorted({n for n in names if names.count(n) > 1}):
        issues.append(
            Issue(
                severity="error",
                code="duplicate_entity",
                entity=name,
                message=f"two entities are named {name!r}",
            )
        )
    meanings: dict[str, set[str]] = defaultdict(set)
    for entity in model.entities:
        for term in (entity.name, *entity.synonyms):
            meanings[term.casefold()].add(entity.name)
        for member_name, member in entity.members().items():
            for term in member.synonyms:
                meanings[term.casefold()].add(f"{entity.name}.{member_name}")
    for term, ref in model.vocabulary.terms.items():
        if model.resolve(ref) is None:
            issues.append(
                Issue(
                    severity="error",
                    code="unknown_reference",
                    message=(
                        f"vocabulary term {term!r} means {ref!r}, which is not an entity or member"
                    ),
                )
            )
        meanings[term.casefold()].add(ref)
    for term, refs in sorted(meanings.items()):
        if len(refs) > 1:
            issues.append(
                Issue(
                    severity="error",
                    code="ambiguous_term",
                    message=f"{term!r} means more than one thing: {', '.join(sorted(refs))}",
                )
            )
    return issues


async def validate(model: SemanticModel, catalog: CatalogStore) -> list[Issue]:
    """Every issue in the model, errors first."""
    sources = await _sources(model, catalog)
    issues = _check_names(model)
    for entity in model.entities:
        issues += _check_entity(entity, model, sources)
    return sorted(
        issues, key=lambda i: (i.severity != "error", i.entity or "", i.member or "", i.code)
    )
