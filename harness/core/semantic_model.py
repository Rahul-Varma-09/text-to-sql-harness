"""The semantic model (P2.5): what the business asks about, in its own words, mapped onto tables.

An **entity** is one thing the business counts (shipments, trips, orders) on one table of one
source, owned by a **domain** whose Domain Head certifies its metrics (P2.7). Its **dimensions**
slice and filter; its **metrics** aggregate; its **joins** say how it reaches other entities. A
**vocabulary** maps the business's own terms ("GMV", "FC") to entities and members. QueryIR
names members as ``entity.member``.

These models check shape only. Whether the tables, columns and joins exist and fit is checked
against the catalog by ``harness.semantic.validate``.
"""

from collections import deque
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import Field, StringConstraints, model_validator

from harness.core._base import CoreModel, Identifier, NonEmptyStr, Scalar
from harness.core.query_ir import Filter, FilterOp

ObjectName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][\w]*\.[A-Za-z_][\w$]*$")]
"""``namespace.name`` of a catalog object, e.g. ``silver.sz_shipment``."""
Term = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]


class DimensionType(StrEnum):
    STRING = "string"
    NUMBER = "number"
    TIME = "time"
    BOOLEAN = "boolean"


class Aggregation(StrEnum):
    COUNT = "count"
    COUNT_DISTINCT = "count_distinct"
    SUM = "sum"
    AVG = "avg"
    MIN = "min"
    MAX = "max"


NUMERIC_AGGREGATIONS = frozenset({Aggregation.SUM, Aggregation.AVG})


class Cardinality(StrEnum):
    MANY_TO_ONE = "many_to_one"
    ONE_TO_ONE = "one_to_one"
    ONE_TO_MANY = "one_to_many"


class Dimension(CoreModel):
    name: Identifier
    column: NonEmptyStr
    type: DimensionType
    description: str = ""
    synonyms: tuple[Term, ...] = ()


class MetricFilter(CoreModel):
    """Restricts what a metric counts, by one of its entity's dimensions."""

    dimension: Identifier
    op: FilterOp
    values: tuple[Scalar, ...] = ()

    @model_validator(mode="after")
    def _arity(self) -> Self:
        # reuse QueryIR's operator arity rules on a stand-in member
        Filter(member="e.m", op=self.op, values=self.values)
        return self


class Metric(CoreModel):
    name: Identifier
    aggregation: Aggregation
    column: NonEmptyStr | None = None
    """What is aggregated; a plain ``count`` counts rows and needs none."""
    filters: tuple[MetricFilter, ...] = ()
    description: str = ""
    synonyms: tuple[Term, ...] = ()
    format: Literal["number", "currency", "percent"] = "number"
    certified: bool = False
    """Set only by the owning Domain Head through certification (P2.7)."""

    @model_validator(mode="after")
    def _column_when_needed(self) -> Self:
        if self.column is None and self.aggregation is not Aggregation.COUNT:
            raise ValueError(f"metric {self.name!r}: {self.aggregation.value} needs a column")
        return self


class JoinKey(CoreModel):
    column: NonEmptyStr
    """On this entity's table."""
    to_column: NonEmptyStr
    """On the target entity's table."""


class Join(CoreModel):
    to: Identifier
    keys: tuple[JoinKey, ...] = Field(min_length=1)
    """Column pairs to match (not ``on``: YAML 1.1 reads a bare ``on:`` key as ``true``)."""
    relationship: Cardinality = Cardinality.MANY_TO_ONE


class Entity(CoreModel):
    name: Identifier
    source: Identifier
    table: ObjectName
    domain: Identifier
    """The owning domain: its Domain Head certifies this entity's metrics."""
    primary_key: NonEmptyStr
    description: str = ""
    synonyms: tuple[Term, ...] = ()
    dimensions: tuple[Dimension, ...] = ()
    metrics: tuple[Metric, ...] = ()
    joins: tuple[Join, ...] = ()

    @model_validator(mode="after")
    def _names(self) -> Self:
        names = [d.name for d in self.dimensions] + [m.name for m in self.metrics]
        if duplicates := sorted({n for n in names if names.count(n) > 1}):
            raise ValueError(
                f"entity {self.name!r}: member names used twice: {', '.join(duplicates)}"
            )
        targets = [j.to for j in self.joins]
        if self.name in targets:
            raise ValueError(f"entity {self.name!r} joins itself; model the role as its own entity")
        if repeated := sorted({t for t in targets if targets.count(t) > 1}):
            raise ValueError(f"entity {self.name!r}: more than one join to {', '.join(repeated)}")
        return self

    def dimension(self, name: str) -> Dimension | None:
        return next((d for d in self.dimensions if d.name == name), None)

    def metric(self, name: str) -> Metric | None:
        return next((m for m in self.metrics if m.name == name), None)

    def members(self) -> dict[str, Dimension | Metric]:
        return {**{d.name: d for d in self.dimensions}, **{m.name: m for m in self.metrics}}


class Vocabulary(CoreModel):
    terms: dict[Term, NonEmptyStr] = Field(default_factory=dict)
    """A business term -> the entity (``shipments``) or member (``orders.revenue``) it means."""


class JoinStep(CoreModel):
    entity: Identifier
    join: Join


class SemanticModel(CoreModel):
    entities: tuple[Entity, ...] = ()
    vocabulary: Vocabulary = Field(default_factory=Vocabulary)

    def entity(self, name: str) -> Entity | None:
        return next((e for e in self.entities if e.name == name), None)

    def resolve(self, ref: str) -> Entity | Dimension | Metric | None:
        """An entity (``trips``) or member (``trips.trip_count``) by reference."""
        entity_name, _, member = ref.partition(".")
        entity = self.entity(entity_name)
        if entity is None or not member:
            return entity
        return entity.members().get(member)

    def join_path(self, start: str, end: str) -> list[JoinStep] | None:
        """The shortest chain of joins from ``start`` to ``end`` (either direction of a join
        can be walked), or None when they aren't connected. Ties go to declaration order."""
        if self.entity(start) is None or self.entity(end) is None:
            return None
        edges: dict[str, list[tuple[str, JoinStep]]] = {e.name: [] for e in self.entities}
        for entity in self.entities:
            for join in entity.joins:
                if join.to in edges:
                    edges[entity.name].append((join.to, JoinStep(entity=entity.name, join=join)))
                    edges[join.to].append((entity.name, JoinStep(entity=entity.name, join=join)))
        previous: dict[str, tuple[str, JoinStep] | None] = {start: None}
        queue = deque([start])
        while queue:
            node = queue.popleft()
            if node == end:
                path: list[JoinStep] = []
                while (step := previous[node]) is not None:
                    node, edge = step
                    path.append(edge)
                return path[::-1]
            for neighbour, edge in edges[node]:
                if neighbour not in previous:
                    previous[neighbour] = (node, edge)
                    queue.append(neighbour)
        return None
