"""The governed wrapper (P6.7): who may start which task, the task's own token, child tasks,
cancellation, and the container's lanes."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from pydantic import SecretStr

from app.container import build_container
from app.orchestrators import UnknownOrchestratorError
from harness.config import Settings
from harness.core import (
    AccessDeniedError,
    Budget,
    ConflictError,
    FakeClock,
    InMemoryAuditLog,
    InMemoryCacheStore,
    InMemoryEventStore,
    Principal,
    PrincipalKind,
    Role,
    TaskEnvelope,
    TaskResult,
    TaskStatus,
)
from harness.governance import (
    BudgetLedger,
    CapabilityRegistry,
    Decision,
    Effect,
    InMemoryApprovals,
    Reason,
    TokenService,
    Tool,
    ToolContext,
    ToolContract,
    ToolGateway,
    ToolSpec,
)
from harness.observability import Telemetry
from harness.orchestration import GovernedOrchestrator, InProcessOrchestrator, TaskContext

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
SETTLE = 5.0
ASHA = Principal(
    subject_id="u-asha",
    kind=PrincipalKind.USER,
    display_name="Asha",
    roles=frozenset({Role.ANALYST}),
)
RAVI = Principal(
    subject_id="u-ravi",
    kind=PrincipalKind.USER,
    display_name="Ravi",
    roles=frozenset({Role.ANALYST}),
)
ROOT = Principal(
    subject_id="u-root", kind=PrincipalKind.USER, display_name="Root", roles=frozenset({Role.ADMIN})
)
ANALYST = Principal(
    subject_id="agent-analyst",
    kind=PrincipalKind.AGENT,
    display_name="Analyst agent",
    roles=frozenset({Role.ANALYST}),
    on_behalf_of="u-asha",
)
SCOPES = frozenset({"query.*"})


class Ask(ToolContract):
    question: str


class Answer(ToolContract):
    answer: str


class Rig:
    """A real token service and gateway around the in-process orchestrator."""

    def __init__(self, *, max_depth: int = 2) -> None:
        self.clock = FakeClock(NOW)
        self.cache = InMemoryCacheStore(self.clock)
        self.audit = InMemoryAuditLog()
        self.tokens = TokenService(
            key="k" * 40,
            algorithm="HS256",
            issuer="t2s",
            cache=self.cache,
            audit=self.audit,
            clock=self.clock,
            key_prefix="",
            default_ttl_s=900,
            max_ttl_s=3600,
            delegation_max_depth=max_depth,
        )
        spec = ToolSpec(
            name="query.ask",
            version="1.0.0",
            summary="ask",
            description="ask",
            effect=Effect.READ,
            roles=frozenset({Role.ANALYST}),
            input_model=Ask,
            output_model=Answer,
            budget_units=1,
            examples=({"question": "x"},),
        )

        async def ask(args: Ask, ctx: ToolContext) -> Answer:
            return Answer(answer=f"{ctx.principal.subject_id}: {args.question}")

        self.gateway = ToolGateway(
            CapabilityRegistry([Tool(spec, ask)]),
            self.tokens,
            BudgetLedger(self.cache, self.clock),
            InMemoryApprovals(),
            self.audit,
            self.clock,
            delegation_max_depth=max_depth,
        )
        self.contexts: dict[str, TaskContext] = {}
        self.release = asyncio.Event()
        self.inner = InProcessOrchestrator(
            self.gateway,
            InMemoryEventStore(),
            self.clock,
            max_concurrent=4,
            handlers={"test.ask": self._ask, "test.hold": self._hold},
        )
        self.orch = GovernedOrchestrator(
            self.inner,
            self.tokens,
            self.audit,
            self.clock,
            default_tool_units=20,
            max_depth=max_depth,
        )

    async def _ask(self, envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
        result = await ctx.call("query.ask", {"question": "revenue"})
        return TaskResult(
            output={
                "decision": result.decision.value,
                "reason": result.reason.value,
                **(result.output or {}),
            }
        )

    async def _hold(self, envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
        self.contexts[str(envelope.task_id)] = ctx
        await self.release.wait()
        return TaskResult()

    async def user_token(self, principal: Principal = ASHA, units: int = 100) -> str:
        return (await self.tokens.issue(principal, SCOPES, budget_units=units, by=principal)).token

    async def started(self, task: TaskEnvelope) -> TaskContext:
        """Wait until a ``test.hold`` task is running and hand back its context."""
        for _ in range(100):
            if str(task.task_id) in self.contexts:
                return self.contexts[str(task.task_id)]
            await asyncio.sleep(0.01)
        raise AssertionError("the task never started")


def task(kind: str = "test.ask", principal: Principal = ASHA, **changes: Any) -> TaskEnvelope:
    fields: dict[str, Any] = {
        "kind": kind,
        "principal": principal,
        "scopes": SCOPES,
        "budget": Budget(max_steps=4, max_input_tokens=1000),
        "created_at": NOW,
        **changes,
    }
    return TaskEnvelope(**fields)


@pytest.fixture
def rig() -> Rig:
    return Rig()


# ------------------------------------------------------------------ submitting


async def test_a_users_task_runs_on_its_own_narrowed_token(rig: Rig) -> None:
    user_token = await rig.user_token()
    held = await rig.tokens.verify(user_token)
    job = task()
    run = await rig.orch.submit(job, user_token)
    done = await rig.orch.wait(job.task_id, SETTLE)
    assert done.status is TaskStatus.SUCCEEDED
    assert done.result is not None
    assert done.result.output == {
        "decision": "allowed",
        "reason": "ok",
        "answer": "u-asha: revenue",
    }
    assert run.token_id != held.token_id
    (issued,) = [
        e
        for e in await rig.audit.entries(action_prefix="governance.token.issued")
        if e.subject == run.token_id
    ]
    assert issued.details["lineage"] == [held.token_id]  # revoking the user's stops the task
    assert issued.details["depth"] == 0  # narrowed, not delegated
    assert issued.details["budget_units"] == 20  # ORCH_TOOL_UNITS


async def test_submitting_is_audited(rig: Rig) -> None:
    job = task()
    run = await rig.orch.submit(job, await rig.user_token())
    (entry,) = await rig.audit.entries(action_prefix="orchestration.task.submitted")
    assert (entry.actor, entry.subject) == ("user:u-asha", str(job.task_id))
    assert entry.details["kind"] == "test.ask"
    assert entry.details["token_id"] == run.token_id
    await rig.orch.wait(job.task_id, SETTLE)


async def test_the_default_budget_is_capped_at_the_submitters(rig: Rig) -> None:
    run = await rig.orch.submit(task(), await rig.user_token(units=5))
    claims = list(await rig.audit.entries(action_prefix="governance.token.issued"))
    assert next(e for e in claims if e.subject == run.token_id).details["budget_units"] == 5
    await rig.orch.wait(run.task_id, SETTLE)


@pytest.mark.parametrize(
    ("changes", "error", "match"),
    [
        ({"kind": "test.nothing"}, ValueError, "no task kind"),
        ({"scopes": frozenset({"semantic.search"})}, AccessDeniedError, "tools its submitter"),
        ({"principal": RAVI}, AccessDeniedError, "runs as its submitter"),
        (
            {"budget": Budget(max_steps=4, max_input_tokens=1000, max_tool_units=500)},
            AccessDeniedError,
            "more budget",
        ),
        (
            {"budget": Budget(max_steps=4, max_input_tokens=1000, deadline=NOW)},
            ValueError,
            "deadline has already passed",
        ),
    ],
    ids=["unknown-kind", "wider-scopes", "someone-else", "over-budget", "past-deadline"],
)
async def test_what_cant_be_submitted(
    rig: Rig, changes: dict[str, Any], error: type[Exception], match: str
) -> None:
    with pytest.raises(error, match=match):
        await rig.orch.submit(task(**changes), await rig.user_token())


async def test_a_bad_token_starts_nothing(rig: Rig) -> None:
    with pytest.raises(AccessDeniedError, match="can't be used"):
        await rig.orch.submit(task(), "forged")
    token = await rig.user_token()
    await rig.tokens.revoke((await rig.tokens.verify(token)).token_id, by=ASHA)
    with pytest.raises(AccessDeniedError, match="revoked"):
        await rig.orch.submit(task(), token)
    expiring = (await rig.tokens.issue(ASHA, SCOPES, budget_units=5, by=ASHA, ttl_s=60)).token
    rig.clock.advance(timedelta(seconds=60))
    with pytest.raises(AccessDeniedError, match="expired"):
        await rig.orch.submit(task(), expiring)


async def test_the_tasks_token_expires_by_its_deadline(rig: Rig) -> None:
    deadline = NOW + timedelta(seconds=120)
    job = task(budget=Budget(max_steps=4, max_input_tokens=1000, deadline=deadline))
    run = await rig.orch.submit(job, await rig.user_token())
    issued = next(
        e
        for e in await rig.audit.entries(action_prefix="governance.token.issued")
        if e.subject == run.token_id
    )
    assert issued.details["expires_at"] == deadline.isoformat()
    await rig.orch.wait(job.task_id, SETTLE)


async def test_an_agent_task_runs_on_a_delegated_token(rig: Rig) -> None:
    job = task(principal=ANALYST)
    run = await rig.orch.submit(job, await rig.user_token())
    done = await rig.orch.wait(job.task_id, SETTLE)
    assert done.result is not None
    assert done.result.output["answer"] == "agent-analyst: revenue"  # the gateway allowed it
    issued = next(
        e
        for e in await rig.audit.entries(action_prefix="governance.token.issued")
        if e.subject == run.token_id
    )
    assert (issued.details["principal"], issued.details["depth"]) == ("agent:agent-analyst", 1)


async def test_an_agent_for_someone_else_is_refused_at_the_gateway(rig: Rig) -> None:
    stranger = ANALYST.model_copy(update={"on_behalf_of": "u-ravi"})
    job = task(principal=stranger)
    await rig.orch.submit(job, await rig.user_token())
    done = await rig.orch.wait(job.task_id, SETTLE)
    assert done.result is not None
    assert (done.result.output["decision"], done.result.output["reason"]) == (
        "denied",
        "bad_delegation",
    )


# ------------------------------------------------------------------ child tasks


async def _parent(rig: Rig, principal: Principal = ANALYST) -> tuple[TaskEnvelope, SecretStr]:
    parent = task("test.hold", principal=principal)
    await rig.orch.submit(parent, await rig.user_token())
    ctx = await rig.started(parent)
    return parent, ctx.token


def child(parent: TaskEnvelope, **changes: Any) -> TaskEnvelope:
    fields: dict[str, Any] = {
        "principal": parent.principal,
        "parent_task_id": parent.task_id,
        "delegation_depth": parent.delegation_depth + 1,
        "budget": Budget(max_steps=2, max_input_tokens=500),
        **changes,
    }
    return task(**fields)


async def test_a_child_task_runs_on_its_parents_token(rig: Rig) -> None:
    parent, token = await _parent(rig)
    kid = child(parent)
    run = await rig.orch.submit(kid, token.get_secret_value())
    done = await rig.orch.wait(kid.task_id, SETTLE)
    assert done.status is TaskStatus.SUCCEEDED
    parent_run = await rig.orch.get(parent.task_id)
    issued = next(
        e
        for e in await rig.audit.entries(action_prefix="governance.token.issued")
        if e.subject == run.token_id
    )
    assert parent_run.token_id in issued.details["lineage"]  # type: ignore[operator]
    rig.release.set()


@pytest.mark.parametrize(
    ("changes", "error", "match"),
    [
        ({"delegation_depth": 2}, ValueError, "parent's plus one"),
        (
            {"budget": Budget(max_steps=9, max_input_tokens=500)},
            AccessDeniedError,
            "fit within its parent",
        ),
    ],
    ids=["wrong-depth", "bigger-budget"],
)
async def test_a_child_never_outgrows_its_parent(
    rig: Rig, changes: dict[str, Any], error: type[Exception], match: str
) -> None:
    parent, token = await _parent(rig)
    with pytest.raises(error, match=match):
        await rig.orch.submit(child(parent, **changes), token.get_secret_value())
    rig.release.set()


async def test_a_child_needs_its_parents_token_and_a_running_parent(rig: Rig) -> None:
    parent, token = await _parent(rig)
    with pytest.raises(AccessDeniedError, match="parent task's token"):
        await rig.orch.submit(child(parent), await rig.user_token())
    rig.release.set()
    await rig.orch.wait(parent.task_id, SETTLE)
    with pytest.raises(ConflictError, match="not running"):
        await rig.orch.submit(child(parent), token.get_secret_value())


async def test_children_nest_no_deeper_than_the_max() -> None:
    rig = Rig(max_depth=1)
    parent, token = await _parent(rig, ASHA)
    kid = child(parent, kind="test.hold")
    await rig.orch.submit(kid, token.get_secret_value())
    kid_token = (await rig.started(kid)).token
    with pytest.raises(AccessDeniedError, match="at most 1 deep"):
        await rig.orch.submit(child(kid), kid_token.get_secret_value())
    rig.release.set()


# ------------------------------------------------------------------ cancelling


async def test_cancelling_stops_the_task_and_its_token(rig: Rig) -> None:
    parent, token = await _parent(rig)
    kid = child(parent, kind="test.hold")
    await rig.orch.submit(kid, token.get_secret_value())
    kid_token = (await rig.started(kid)).token
    with pytest.raises(AccessDeniedError, match="only whoever"):
        await rig.orch.cancel(parent.task_id, RAVI)
    cancelled = await rig.orch.cancel(parent.task_id, ASHA, "wrong question")  # it ran for her
    assert (cancelled.status, cancelled.cancelled_by) == (TaskStatus.CANCELLED, "user:u-asha")
    for leftover in (token, kid_token):  # the child's token came from the parent's
        late = await rig.gateway.call(leftover.get_secret_value(), "query.ask", {"question": "x"})
        assert (late.decision, late.reason) == (Decision.DENIED, Reason.TOKEN_REVOKED)
    (entry,) = await rig.audit.entries(action_prefix="orchestration.task.cancelled")
    assert (entry.actor, entry.note) == ("user:u-asha", "wrong question")
    await rig.orch.cancel(kid.task_id, ROOT)  # an admin may stop anything


# ------------------------------------------------------------------ the container


def test_the_container_has_a_governed_orchestrator_per_lane(
    settings: Settings, telemetry: Telemetry
) -> None:
    container = build_container(settings, telemetry=telemetry)
    lanes = container.orchestrators
    assert set(lanes) == {"interactive", "background"}
    assert lanes["interactive"] is lanes["background"]  # both in_process: one instance
    assert isinstance(lanes["interactive"].inner, InProcessOrchestrator)
    assert lanes["interactive"].kinds() == frozenset(
        {"agent.analyst", "agent.growth_advisor", "agent.metadata_steward"}
    )


def test_an_unknown_orchestrator_is_refused(settings: Settings, telemetry: Telemetry) -> None:
    orchestration = settings.orchestration.model_copy(update={"background": "scion"})
    broken = settings.model_copy(update={"orchestration": orchestration})
    with pytest.raises(UnknownOrchestratorError, match="scion"):
        _ = build_container(broken, telemetry=telemetry).orchestrators
