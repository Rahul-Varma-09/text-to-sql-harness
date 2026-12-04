"""The insights sweep's queries (P7.2): a rule's QueryIR run the way chat runs one (plan,
compile, validate with EXPLAIN, execute), as the sweep's own service principal under
INSIGHTS_DB_ROLE. No model is involved; a refused or failed query fails that rule only."""

from typing import TYPE_CHECKING

from harness.core import (
    Principal,
    PrincipalKind,
    QueryFailedError,
    QueryIR,
    Role,
    SourceUnavailableError,
)
from harness.insights import RuleRows

if TYPE_CHECKING:
    from app.container import Container

SWEEP_ID = "insights-sweep"


def sweep_principal(db_role: str) -> Principal:
    return Principal(
        subject_id=SWEEP_ID,
        kind=PrincipalKind.SERVICE,
        display_name="Insights sweep",
        roles=frozenset({Role.ANALYST}),
        db_role=db_role,
    )


class SweepQueries:
    def __init__(self, container: Container) -> None:
        self._container = container
        self._principal = sweep_principal(container.settings.insights.db_role)

    async def run(self, ir: QueryIR) -> RuleRows:
        c = self._container
        if c.compiler is None or c.executor is None:
            raise SourceUnavailableError("no query compiler is configured")
        model = await c.semantic.model()
        plan = c.planner.plan(ir, model)
        compiled = await c.compiler.compile(plan, self._principal)
        validation = await c.sql_validator.validate(
            compiled, plan, model, self._principal, c.source_pool.get(plan.source_id)
        )
        if not validation.ok:
            codes = ", ".join(sorted({i.code.value for i in validation.issues}))
            raise QueryFailedError(f"the SQL validator refused the rule's query ({codes})")
        execution = await c.executor.run(plan, validation, self._principal)
        return RuleRows(keys=plan.result_keys(), result=execution.result)
