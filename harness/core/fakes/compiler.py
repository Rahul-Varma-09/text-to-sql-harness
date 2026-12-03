"""In-memory QueryCompiler: a readable stand-in statement and scripted rows, no engine."""

from collections.abc import Collection, Mapping, Sequence

from harness.core._base import Scalar
from harness.core.errors import AccessDeniedError
from harness.core.ports.compiler import QueryPlan
from harness.core.ports.source import CompiledQuery, QueryResult, ResultColumn
from harness.core.principal import Principal

Row = Mapping[str, Scalar | None]


class FakeQueryCompiler:
    """Compiles to a ``-- fake`` statement naming the plan's members; ``execute`` returns
    ``rows`` (by member ref) cut to the plan's limit. Every call is kept for assertions."""

    def __init__(self, rows: Sequence[Row] = ()) -> None:
        self._rows = list(rows)
        self.compiled: list[QueryPlan] = []
        self.executed: list[QueryPlan] = []
        self.warmed: list[str] = []

    @staticmethod
    def _require_role(principal: Principal) -> None:
        if principal.db_role is None:
            raise AccessDeniedError("the principal has no database role")

    async def compile(self, plan: QueryPlan, principal: Principal) -> CompiledQuery:
        self._require_role(principal)
        self.compiled.append(plan)
        ir = plan.ir
        selected = ", ".join([*ir.dimensions, *ir.metrics])
        return CompiledQuery(
            engine=plan.source_engine,
            statement=f"-- fake\nSELECT {selected} LIMIT {plan.fetch_limit}",
            native={"members": [*ir.dimensions, *ir.metrics], "limit": plan.fetch_limit},
        )

    async def execute(self, plan: QueryPlan, principal: Principal) -> QueryResult:
        self._require_role(principal)
        self.executed.append(plan)
        names = [*plan.ir.dimensions, *plan.ir.metrics]
        rows = [tuple(row.get(n) for n in names) for row in self._rows[: plan.fetch_limit]]
        return QueryResult(
            columns=tuple(ResultColumn(name=n, native_type="fake") for n in names),
            rows=tuple(rows[: plan.limit]),
            truncated=len(rows) > plan.limit,
            elapsed_ms=0,
        )

    async def warm(self, db_roles: Collection[str]) -> None:
        self.warmed.extend(db_roles)
