"""Insights queries: a QueryIR run the way chat runs one (plan, compile, validate with
EXPLAIN, execute), with no model involved. The sweep (P7.2) runs as its own service principal
under INSIGHTS_DB_ROLE, where a refused or failed query fails that rule only;
``explain_change`` (P7.4) runs as its caller, under the caller's database role."""

from typing import TYPE_CHECKING
from uuid import UUID

from harness.core import (
    Principal,
    PrincipalKind,
    QueryFailedError,
    QueryIR,
    Role,
    SourceUnavailableError,
    VerdictDecision,
)
from harness.governance import ApprovalRequest
from harness.governance import Verdict as ApprovalVerdict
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


class QueriesAs:
    """Runs QueryIR as ``principal``."""

    def __init__(self, container: Container, principal: Principal) -> None:
        self._container = container
        self._principal = principal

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
            raise QueryFailedError(f"the SQL validator refused the query ({codes})")
        execution = await c.executor.run(plan, validation, self._principal)
        return RuleRows(keys=plan.result_keys(), result=execution.result)


class SweepQueries(QueriesAs):
    """The sweep's queries, as its service principal."""

    def __init__(self, container: Container) -> None:
        super().__init__(container, sweep_principal(container.settings.insights.db_role))


# ------------------------------------------------------------------ Laya on held calls (P7.9)

FINDINGS_ARGUMENT = {"insights.send_digest": "finding_ids", "insights.create_ticket": "finding_id"}
SEVERITY = (VerdictDecision.REJECT, VerdictDecision.HOLD, VerdictDecision.APPROVE)


class LayaReviewer:
    """Laya's verdict on a held delivery call (P6.5's ``ApprovalReviewer``): her verdicts on
    the findings it would send, the worst deciding. Advice for the approver; other tools get
    none. Bound to the container once it exists (approvals are built before Laya is)."""

    def __init__(self) -> None:
        self._container: Container | None = None

    def bind(self, container: Container) -> None:
        self._container = container

    async def review(self, request: ApprovalRequest) -> ApprovalVerdict | None:
        key = FINDINGS_ARGUMENT.get(request.tool)
        if key is None or self._container is None:
            return None
        c = self._container
        raw = request.arguments.get(key)
        ids = raw if isinstance(raw, list) else [raw]
        decisions, reasons, rules = [], [], []
        for value in ids:
            finding = await c.insights.get(UUID(str(value)))
            verdict = (await c.laya.judge(finding)).verdict
            decisions.append(verdict.decision)
            rules += [r for r in verdict.rule_ids if r not in rules]
            if verdict.decision is not VerdictDecision.APPROVE:
                reasons += [f"{finding.title}: {r}" for r in verdict.reasons]
        outcome = min(decisions, key=SEVERITY.index)
        counts = {d: decisions.count(d) for d in SEVERITY if d in decisions}
        summary = ", ".join(f"{n} {d.value}" for d, n in counts.items())
        return ApprovalVerdict(
            reviewer="laya",
            outcome=outcome,
            summary=f"{len(ids)} finding(s): {summary}",
            reasons=tuple(reasons),
            rules=tuple(rules),
            version=c.laya.rules.version,
            at=c.clock.now(),
        )
