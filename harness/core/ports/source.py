"""SourceAdapter port: one per engine (ClickHouse P1.3, Postgres P1.4, MongoDB, Cassandra)."""

from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum
from typing import Protocol, Self, runtime_checkable

from pydantic import (
    AwareDatetime,
    Field,
    JsonValue,
    NonNegativeFloat,
    NonNegativeInt,
    PositiveInt,
    model_validator,
)

from harness.core._base import CoreModel, Identifier, NonEmptyStr, Scalar
from harness.core.principal import Principal


class ObjectKind(StrEnum):
    TABLE = "table"
    VIEW = "view"
    MATERIALIZED_VIEW = "materialized_view"
    COLLECTION = "collection"


class ObjectRef(CoreModel):
    namespace: NonEmptyStr
    """Database, schema or keyspace."""
    name: NonEmptyStr


class ColumnInfo(CoreModel):
    name: NonEmptyStr
    native_type: NonEmptyStr
    """The engine's own type name, e.g. ``LowCardinality(String)``."""
    nullable: bool
    comment: str = ""


class ForeignKey(CoreModel):
    """A key the source itself declares (Postgres has them; ClickHouse doesn't)."""

    columns: tuple[NonEmptyStr, ...] = Field(min_length=1)
    references: ObjectRef
    referenced_columns: tuple[NonEmptyStr, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _same_arity(self) -> Self:
        if len(self.columns) != len(self.referenced_columns):
            raise ValueError("a foreign key needs as many referenced columns as columns")
        return self


class SourceObject(CoreModel):
    ref: ObjectRef
    kind: ObjectKind
    columns: tuple[ColumnInfo, ...] = Field(min_length=1)
    primary_key: tuple[NonEmptyStr, ...] = ()
    sort_key: tuple[NonEmptyStr, ...] = ()
    partition_key: tuple[NonEmptyStr, ...] = ()
    foreign_keys: tuple[ForeignKey, ...] = ()
    estimated_rows: NonNegativeInt | None = None
    comment: str = ""
    engine: str = ""
    """The source's storage engine as it reports it, e.g. ``ReplacingMergeTree(event_ts)``;
    compilers read it (a ReplacingMergeTree needs ``FINAL`` to count each row once)."""


class ColumnProfile(CoreModel):
    column: NonEmptyStr
    null_fraction: NonNegativeFloat
    distinct_estimate: NonNegativeInt
    min_value: Scalar | None = None
    max_value: Scalar | None = None
    top_values: tuple[tuple[Scalar, NonNegativeInt], ...] = ()
    """Most frequent values with their counts, for the value index (P2.9)."""
    sampled_rows: NonNegativeInt


class QueryLogEntry(CoreModel):
    statement: NonEmptyStr
    executed_at: AwareDatetime
    duration_ms: NonNegativeInt
    rows_read: NonNegativeInt | None = None
    user: str | None = None


class CompiledQuery(CoreModel):
    """What a compiler emits and an adapter runs: SQL text, or a JSON pipeline for MongoDB."""

    engine: Identifier
    statement: NonEmptyStr
    parameters: dict[str, Scalar | None] = Field(default_factory=dict)
    native: dict[str, JsonValue] | None = None
    """The engine-level query the statement came from (Cube's JSON query), when a semantic
    layer compiled it."""


class ExplainResult(CoreModel):
    estimated_rows_scanned: NonNegativeInt | None
    plan: str


class ResultColumn(CoreModel):
    name: NonEmptyStr
    native_type: NonEmptyStr


class QueryResult(CoreModel):
    columns: tuple[ResultColumn, ...]
    rows: tuple[tuple[Scalar | None, ...], ...]
    truncated: bool
    """True when the row cap cut the result short."""
    rows_scanned: NonNegativeInt | None = None
    elapsed_ms: NonNegativeInt


class ValueOverlap(CoreModel):
    """How many distinct non-null values of a child column (in a sample) exist in a parent
    column: the data-side evidence for a relationship."""

    child_distinct: NonNegativeInt
    matched: NonNegativeInt
    sampled_rows: NonNegativeInt

    @property
    def ratio(self) -> float:
        return self.matched / self.child_distinct if self.child_distinct else 0.0


class ConnectionCheck(CoreModel):
    ok: bool
    detail: str
    """Human-readable status; never contains credentials."""


SOURCES_ENTRY_POINT_GROUP = "t2s.sources"
"""Entry-point group of source adapter factories, named by ``SOURCE__<ID>__ADAPTER``."""


@runtime_checkable
class SourceAdapter(Protocol):
    @property
    def source_id(self) -> str: ...

    @property
    def engine(self) -> str: ...

    async def test_connection(self) -> ConnectionCheck: ...

    async def introspect(self) -> Sequence[SourceObject]: ...

    async def profile(
        self, ref: ObjectRef, sample_rows: PositiveInt
    ) -> Sequence[ColumnProfile]: ...

    async def read_query_log(
        self, since: datetime, limit: PositiveInt
    ) -> Sequence[QueryLogEntry]: ...

    async def value_overlap(
        self,
        child: ObjectRef,
        child_column: str,
        parent: ObjectRef,
        parent_column: str,
        sample_rows: PositiveInt,
    ) -> ValueOverlap:
        """Sample up to ``sample_rows`` non-null child values; count the distinct ones and how
        many of them exist in the parent column. Unknown objects or columns raise
        ``QueryFailedError``. Runs as the source's service identity (ingestion, not a user)."""
        ...

    async def explain(self, query: CompiledQuery, principal: Principal) -> ExplainResult: ...

    async def execute(
        self, query: CompiledQuery, principal: Principal, max_rows: PositiveInt, timeout_s: float
    ) -> QueryResult:
        """Run under ``principal.db_role``; stop at ``max_rows`` and set ``truncated``."""
        ...
