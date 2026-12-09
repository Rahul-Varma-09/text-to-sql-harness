"""The governed orchestration rig (P6.7): a real token service and gateway around the in-process
orchestrator, with test tasks. Shared by the orchestration and cost-ledger tests."""

import asyncio
from datetime import UTC, datetime
from typing import Any

from harness.core import (
    Budget,
    FakeClock,
    InMemoryAuditLog,
    InMemoryCacheStore,
    InMemoryEventStore,
    Principal,
    PrincipalKind,
    Role,
    TaskEnvelope,
    TaskResult,
)
from harness.governance import (
    BudgetLedger,
    CapabilityRegistry,
    Effect,
    InMemoryApprovals,
    TokenService,
    Tool,
    ToolContext,
    ToolContract,
    ToolGateway,
    ToolSpec,
)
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
