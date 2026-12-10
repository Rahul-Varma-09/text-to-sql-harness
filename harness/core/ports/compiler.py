"""QueryCompiler port (P3.5): turns a planned QueryIR into a source's own query and runs it.

The planner (``harness.query``) resolves everything the IR leaves relative (dates, limits,
member types) into a ``QueryPlan``; a compiler adapter (Cube first) only translates and runs.
``compile`` returns the SQL the source will execute, so the validator (P3.6) and EXPLAIN see
exactly what runs; ``execute`` runs it under the principal's database role."""

from collections.abc import Collection
from datetime import date
from typing import Literal, Protocol, Self, runtime_checkable

from pydantic import PositiveInt, model_validator

from harness.core._base import CoreModel, Identifier, NonEmptyStr
from harness.core.ports.source import CompiledQuery, QueryResult
from harness.core.principal import Principal
from harness.core.query_ir import Granularity, QueryIR
from harness.core.semantic_model import Aggregation, DimensionType

COMPILERS_ENTRY_POINT_GROUP = "t2s.compilers"
"""Entry-point group of query compiler factories, selected by SEMANTIC_ENGINE."""


class PlannedMember(CoreModel):
    ref: NonEmptyStr
    kind: Literal["metric", "dimension"]
    type: DimensionType | None = None
    """The dimension's type; None for metrics (they compare as numbers)."""
    domain: Identifier
    aggregation: Aggregation | None = None
    """The metric's aggregation; None for dimensions."""
    format: Literal["number", "currency", "percent"] = "number"
    """How the metric's values read; dimensions are ``number``."""

    @property
    def additive(self) -> bool:
        """Sums and counts add up across groups; averages, extremes and distinct counts don't."""
        return self.aggregation in {Aggregation.SUM, Aggregation.COUNT}


class ResolvedWindow(CoreModel):
    """The IR's time window with its period turned into inclusive calendar dates."""

    dimension: NonEmptyStr
    start: date
    end: date
    granularity: Granularity | None = None

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.start > self.end:
            raise ValueError("start must not be after end")
        return self


class QueryPlan(CoreModel):
    ir: QueryIR
    source_id: Identifier
    source_engine: Identifier
    """The source's adapter (``clickhouse``): the SQL dialect compiled queries are in."""
    members: dict[str, PlannedMember]
    """Every member the IR names."""
    window: ResolvedWindow | None = None
    limit: PositiveInt
    """Rows the answer shows: the IR's limit, or the row cap."""
    fetch_limit: PositiveInt
    """Rows to ask for: one more than ``limit`` when the IR set none, so a cut is visible."""
    timezone: NonEmptyStr
    """IANA zone dates are in (``today``, day boundaries, time buckets)."""
    today: date
    bridge: Identifier | None = None
    """The entity the query is asked from when none of its own reaches the others (orders
    by FC: shipments); its members aren't in the result."""
    join_paths: tuple[tuple[Identifier, ...], ...] = ()
    """With a bridge: the entities on each join path from it (Cube's ``joinHints``)."""
    repeated: tuple[Identifier, ...] = ()
    """Entities whose metrics are broken down by members of an entity on their many side
    (orders by a shipment's FC): Cube counts each row once per group, but a row linked to
    several groups is in each, so the groups don't add up to the total."""

    @property
    def time_key(self) -> str | None:
        """The result column of the time buckets (``orders.order_date.month``), if any."""
        if self.window is None or self.window.granularity is None:
            return None
        return f"{self.window.dimension}.{self.window.granularity.value}"

    def result_keys(self) -> list[str]:
        """The result's columns, in order: dimensions, the time bucket, then metrics."""
        time = [self.time_key] if self.time_key else []
        return [*self.ir.dimensions, *time, *self.ir.metrics]


@runtime_checkable
class QueryCompiler(Protocol):
    async def compile(self, plan: QueryPlan, principal: Principal) -> CompiledQuery:
        """The statement the source runs for ``plan`` as ``principal`` (dialect
        ``plan.source_engine``), with ``native`` set to the engine-level query when there
        is one. Refuses a principal without a database role."""
        ...

    async def execute(self, plan: QueryPlan, principal: Principal) -> QueryResult:
        """Run ``plan`` under ``principal.db_role``: at most ``plan.limit`` rows, with
        ``truncated`` set when more existed."""
        ...

    async def warm(self, db_roles: Collection[str]) -> None:
        """Prepare for the first queries of each role (e.g. compile the model); best effort."""
        ...
