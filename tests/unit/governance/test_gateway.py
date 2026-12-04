"""P6.2 the tool gateway: one test per check (token, allow-list, delegation, role policy,
arguments, budget, approval), what happens to an allowed call (masking, failures), the audit
trail and the span, then the Phase 6 gateway scenarios by name."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from harness.core import (
    FakeClock,
    InMemoryAuditLog,
    InMemoryCacheStore,
    NotFoundError,
    Principal,
    PrincipalKind,
    Role,
)
from harness.governance import (
    BudgetLedger,
    CapabilityRegistry,
    CapabilityToken,
    Decision,
    Effect,
    GatewayResult,
    Grant,
    InMemoryApprovals,
    InMemoryTokens,
    PolicyDecision,
    Reason,
    SpecPolicy,
    Tool,
    ToolContext,
    ToolContract,
    ToolGateway,
    ToolSpec,
    mask,
)
from harness.observability import Tracer

NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
ASHA = Principal(
    subject_id="u-asha",
    kind=PrincipalKind.USER,
    display_name="Asha",
    roles=frozenset({Role.ANALYST}),
    db_role="harness_ro",
)
AGENT = Principal(
    subject_id="agent-analyst",
    kind=PrincipalKind.AGENT,
    display_name="Analyst agent",
    roles=frozenset({Role.ANALYST, Role.ADMIN}),
    db_role="harness_ro",
    on_behalf_of="u-asha",
)
HERMES = Principal(
    subject_id="agent-hermes",
    kind=PrincipalKind.AGENT,
    display_name="Hermes",
    roles=frozenset({Role.ANALYST}),
    on_behalf_of="u-asha",
)


class Ask(ToolContract):
    text: str
    limit: int = 1


class Row(ToolContract):
    name: str
    secret: str


class Rows(ToolContract):
    rows: tuple[Row, ...]


class Sent(ToolContract):
    sent: bool


def spec(name: str, **extra: Any) -> ToolSpec:
    fields: dict[str, Any] = {
        "version": "1.0.0",
        "summary": name,
        "description": name,
        "effect": Effect.READ,
        "roles": frozenset({Role.ANALYST, Role.VIEWER}),
        "input_model": Ask,
        "output_model": Rows,
        "examples": ({"text": "x"},),
        **extra,
    }
    return ToolSpec(name=name, **fields)


class Calls:
    def __init__(self) -> None:
        self.seen: list[tuple[str, Any, ToolContext]] = []

    def handler(self, name: str, result: Any = None, error: Exception | None = None) -> Any:
        async def handle(args: Any, ctx: ToolContext) -> Any:
            self.seen.append((name, args, ctx))
            if error is not None:
                raise error
            return result if result is not None else Rows(rows=(Row(name="a", secret="s1"),))

        return handle


class Rig:
    def __init__(self, *, policy: Any = None, max_depth: int = 2) -> None:
        self.clock = FakeClock(NOW)
        self.calls = Calls()
        self.tokens = InMemoryTokens()
        self.approvals = InMemoryApprovals()
        self.audit = InMemoryAuditLog()
        self.spans = InMemorySpanExporter()
        provider = TracerProvider()
        provider.add_span_processor(SimpleSpanProcessor(self.spans))
        c = self.calls
        read = spec("demo.read", sensitive_fields=("rows[].secret",), budget_units=2)
        notify = spec("notify.send", effect=Effect.EXTERNAL, needs_approval=True, output_model=Sent)
        self.registry = CapabilityRegistry(
            [
                Tool(read, c.handler("demo.read")),
                Tool(spec("demo.admin", roles=frozenset({Role.ADMIN})), c.handler("demo.admin")),
                Tool(notify, c.handler("notify.send", Sent(sent=True))),
                Tool(
                    spec("demo.boom"),
                    c.handler("demo.boom", error=RuntimeError("password=hunter2")),
                ),
                Tool(
                    spec("demo.missing"),
                    c.handler("demo.missing", error=NotFoundError("no order 42")),
                ),
                Tool(spec("demo.liar"), c.handler("demo.liar", Sent(sent=True))),
            ]
        ).freeze()
        self.gateway = ToolGateway(
            self.registry,
            self.tokens,
            BudgetLedger(InMemoryCacheStore(self.clock), self.clock),
            self.approvals,
            self.audit,
            self.clock,
            delegation_max_depth=max_depth,
            policy=policy,
            tracer=Tracer("governance", provider),
        )

    def token(
        self,
        principal: Principal = ASHA,
        scopes: tuple[str, ...] = ("demo.*", "notify.send"),
        *,
        budget: int = 10,
        ttl_s: int = 300,
        chain: tuple[Grant, ...] = (),
        token_id: str = "t-1",  # noqa: S107 - an id, not a secret
    ) -> str:
        return self.tokens.issue(
            CapabilityToken(
                token_id=token_id,
                principal=principal,
                scopes=frozenset(scopes),
                budget_units=budget,
                issued_at=NOW,
                expires_at=NOW + timedelta(seconds=ttl_s),
                chain=chain,
            )
        )

    async def call(
        self, token: str, tool: str = "demo.read", args: Mapping[str, Any] | None = None
    ) -> GatewayResult:
        return await self.gateway.call(token, tool, {"text": "hi"} if args is None else args)


ASHA_GRANT = Grant(
    subject_id="u-asha",
    kind=PrincipalKind.USER,
    roles=frozenset({Role.ANALYST}),
    scopes=frozenset({"demo.*"}),
)


def denied(result: GatewayResult, reason: Reason) -> None:
    assert (result.decision, result.reason) == (Decision.DENIED, reason), result.message
    assert result.output is None
    assert result.units == 0


# ------------------------------------------------------------------ an allowed call


async def test_an_allowed_call_runs_as_the_caller_and_reports_its_cost() -> None:
    rig = Rig()
    result = await rig.call(rig.token())
    assert (result.decision, result.reason) == (Decision.ALLOWED, Reason.OK)
    assert result.output == {"rows": [{"name": "a", "secret": "s1"}]}  # a person: unmasked
    assert (result.units, result.remaining_units) == (2, 8)
    ((name, args, ctx),) = rig.calls.seen
    assert (name, args.text, args.limit) == ("demo.read", "hi", 1)  # validated, defaults filled
    assert ctx.principal == ASHA
    assert ctx.call_id == result.call_id


# ------------------------------------------------------------------ 1. token


async def test_an_unknown_token_is_refused() -> None:
    rig = Rig()
    denied(await rig.call("not-a-token"), Reason.TOKEN_INVALID)
    assert rig.calls.seen == []


async def test_a_revoked_token_is_refused() -> None:
    rig = Rig()
    token = rig.token()
    rig.tokens.revoke("t-1")
    denied(await rig.call(token), Reason.TOKEN_REVOKED)


async def test_an_expired_token_is_refused() -> None:
    rig = Rig()
    token = rig.token(ttl_s=60)
    rig.clock.advance(timedelta(seconds=60))
    denied(await rig.call(token), Reason.TOKEN_EXPIRED)


# ------------------------------------------------------------------ 2. allow-list


async def test_a_tool_not_in_the_registry_is_refused() -> None:
    rig = Rig()
    result = await rig.call(rig.token(scopes=("shell.*",)), "shell.exec", {"cmd": "rm -rf /"})
    denied(result, Reason.UNKNOWN_TOOL)


@pytest.mark.parametrize(
    ("scopes", "tool", "allowed"),
    [
        (("demo.read",), "demo.read", True),
        (("demo.*",), "demo.read", True),
        (("demo.read",), "demo.admin", False),
        (("notify.send",), "demo.read", False),
    ],
)
async def test_a_token_reaches_only_its_scopes(
    scopes: tuple[str, ...], tool: str, allowed: bool
) -> None:
    rig = Rig()
    admin = ASHA.model_copy(update={"roles": frozenset({Role.ANALYST, Role.ADMIN})})
    result = await rig.call(rig.token(admin, scopes), tool)
    if allowed:
        assert result.decision is Decision.ALLOWED
    else:
        denied(result, Reason.NOT_IN_SCOPE)


# ------------------------------------------------------------------ 3. delegation


async def test_an_agent_acts_within_what_its_user_delegated() -> None:
    rig = Rig()
    result = await rig.call(rig.token(AGENT, ("demo.read",), chain=(ASHA_GRANT,)))
    assert result.decision is Decision.ALLOWED


async def test_delegation_deeper_than_the_limit_is_refused() -> None:
    rig = Rig(max_depth=1)
    sub = Grant(
        subject_id="agent-analyst",
        kind=PrincipalKind.AGENT,
        roles=AGENT.roles,
        scopes=frozenset({"demo.read"}),
    )
    token = rig.token(AGENT, ("demo.read",), chain=(ASHA_GRANT, sub))
    denied(await rig.call(token), Reason.DELEGATION_TOO_DEEP)
    none = Rig(max_depth=0)
    token = none.token(AGENT, ("demo.read",), chain=(ASHA_GRANT,))
    denied(await none.call(token), Reason.DELEGATION_TOO_DEEP)


@pytest.mark.parametrize(
    "chain",
    [
        (),  # an agent with nobody behind it
        (ASHA_GRANT.model_copy(update={"subject_id": "u-ravi"}),),  # someone else's rights
    ],
    ids=["no chain", "another user's grant"],
)
async def test_an_agent_must_be_delegated_by_its_own_user(chain: tuple[Grant, ...]) -> None:
    rig = Rig()
    denied(await rig.call(rig.token(AGENT, ("demo.read",), chain=chain)), Reason.BAD_DELEGATION)


@pytest.mark.parametrize(
    ("granted", "asked"),
    [
        ({"demo.read"}, ("demo.read", "demo.admin")),  # one tool more
        ({"demo.read"}, ("demo.*",)),  # a whole module from one tool
        ({"demo.*"}, ("notify.send",)),  # another module
    ],
)
async def test_delegation_never_widens_the_scopes(
    granted: set[str], asked: tuple[str, ...]
) -> None:
    rig = Rig()
    grant = ASHA_GRANT.model_copy(update={"scopes": frozenset(granted)})
    tool = asked[0].replace("*", "read")  # a tool the token itself names
    token = rig.token(AGENT, asked, chain=(grant,))
    denied(await rig.call(token, tool), Reason.OVER_SCOPED_DELEGATION)


async def test_a_delegated_call_has_only_the_roles_every_delegator_had() -> None:
    rig = Rig()
    # the agent holds admin, but Asha (who delegated) doesn't: admin-only tools stay shut
    token = rig.token(AGENT, ("demo.*",), chain=(ASHA_GRANT,))
    denied(await rig.call(token, "demo.admin"), Reason.ROLE_DENIED)


# ------------------------------------------------------------------ 4. role policy


async def test_a_role_the_tool_doesnt_allow_is_refused() -> None:
    rig = Rig()
    denied(await rig.call(rig.token(), "demo.admin"), Reason.ROLE_DENIED)


class NoMondays:
    version = "test-1"

    def decide(
        self,
        principal: Principal,
        roles: frozenset[Role],
        spec: ToolSpec,
        arguments: Mapping[str, Any],
    ) -> PolicyDecision:
        allowed = arguments.get("text") != "monday"
        return PolicyDecision(allowed=allowed, reason="not on mondays", version=self.version)

    def clears(
        self, principal: Principal, roles: frozenset[Role], spec: ToolSpec, path: str
    ) -> bool:
        return False


async def test_the_policy_can_narrow_what_the_spec_allows() -> None:
    rig = Rig(policy=NoMondays())
    result = await rig.call(rig.token(), args={"text": "monday"})
    denied(result, Reason.POLICY_DENIED)
    assert result.message == "not on mondays"
    other = await rig.call(rig.token(token_id="t-2"), args={"text": "tuesday"})
    assert other.decision is Decision.ALLOWED


# ------------------------------------------------------------------ 5. arguments


async def test_arguments_must_match_the_input_contract() -> None:
    rig = Rig()
    token = rig.token()
    result = await rig.call(token, args={"limit": "many", "extra": True})
    denied(result, Reason.INVALID_ARGUMENTS)
    assert any(e.startswith("text:") for e in result.errors)
    assert any(e.startswith("limit:") for e in result.errors)
    assert any(e.startswith("extra:") for e in result.errors)
    assert rig.calls.seen == []
    assert (await rig.call(token)).remaining_units == 8  # the refused call cost nothing


# ------------------------------------------------------------------ 6. budget


async def test_a_token_stops_when_its_budget_is_spent() -> None:
    rig = Rig()
    token = rig.token(budget=5)
    first, second = await rig.call(token), await rig.call(token)
    assert (first.remaining_units, second.remaining_units) == (3, 1)
    third = await rig.call(token)  # costs 2, 1 left
    denied(third, Reason.BUDGET_EXHAUSTED)
    assert "costs 2 units" in third.message
    other = await rig.call(rig.token(budget=5, token_id="t-2"))  # budgets are per token
    assert other.remaining_units == 3


async def test_a_failing_call_still_costs_its_units() -> None:
    rig = Rig()
    token = rig.token(budget=1)
    assert (await rig.call(token, "demo.boom")).decision is Decision.FAILED
    denied(await rig.call(token, "demo.boom"), Reason.BUDGET_EXHAUSTED)


# ------------------------------------------------------------------ 7. approval


async def test_a_tool_that_needs_approval_is_held_not_run() -> None:
    rig = Rig()
    result = await rig.call(rig.token(), "notify.send", {"text": "weekly digest"})
    assert (result.decision, result.reason) == (Decision.HELD, Reason.APPROVAL_REQUIRED)
    assert result.output is None
    assert rig.calls.seen == []  # nothing left the harness
    (request,) = rig.approvals.requests
    assert (request.approval_id, request.call_id, request.tool) == (
        result.approval_id,
        result.call_id,
        "notify.send",
    )
    assert request.arguments == {"text": "weekly digest", "limit": 1}
    assert (request.principal, request.token_id) == (ASHA, "t-1")
    assert result.units == 1


# ------------------------------------------------------------------ after the checks


async def test_an_agent_sees_sensitive_fields_masked() -> None:
    rig = Rig()
    result = await rig.call(rig.token(AGENT, ("demo.read",), chain=(ASHA_GRANT,)))
    assert result.output == {"rows": [{"name": "a", "secret": "***"}]}
    assert result.masked == ("rows[].secret",)


async def test_the_policy_decides_who_is_cleared() -> None:
    rig = Rig(policy=NoMondays())  # clears nobody, people included
    assert (await rig.call(rig.token())).masked == ("rows[].secret",)
    read = rig.registry.get("demo.read").spec
    assert SpecPolicy().clears(ASHA, ASHA.roles, read, "rows[].secret")


async def test_a_failing_tool_says_so_without_leaking_its_internals() -> None:
    rig = Rig()
    boom = await rig.call(rig.token(), "demo.boom")
    assert (boom.decision, boom.reason) == (Decision.FAILED, Reason.TOOL_FAILED)
    assert "hunter2" not in boom.message
    assert boom.message == "'demo.boom' failed; the details are in the log"
    missing = await rig.call(rig.token(token_id="t-2"), "demo.missing")
    assert missing.message == "no order 42"  # the harness's own errors are meant for people


async def test_output_outside_the_contract_is_not_passed_on() -> None:
    rig = Rig()
    result = await rig.call(rig.token(), "demo.liar")
    assert (result.decision, result.reason) == (Decision.FAILED, Reason.BAD_OUTPUT)
    assert result.output is None


@pytest.mark.parametrize(
    ("data", "path", "after", "hit"),
    [
        ({"a": "x"}, "a", {"a": "***"}, True),
        ({"a": ["x", "y"]}, "a", {"a": []}, True),
        ({"a": None}, "a", {"a": None}, False),
        (
            {"rows": [{"s": "1"}, {"s": "2"}]},
            "rows[].s",
            {"rows": [{"s": "***"}, {"s": "***"}]},
            True,
        ),
        ({"o": {"p": {"q": "x"}}}, "o.p.q", {"o": {"p": {"q": "***"}}}, True),
        ({"o": {}}, "o.p", {"o": {}}, False),
    ],
)
def test_mask(data: dict[str, Any], path: str, after: dict[str, Any], hit: bool) -> None:
    assert mask(data, path) is hit
    assert data == after


# ------------------------------------------------------------------ audit and tracing


async def test_every_call_is_one_audit_entry_without_its_arguments() -> None:
    rig = Rig()
    agent_token = rig.token(AGENT, ("demo.read",), chain=(ASHA_GRANT,))
    allowed = await rig.call(agent_token, args={"text": "pune revenue"})
    refused = await rig.call("bogus")
    held = await rig.call(rig.token(token_id="t-2"), "notify.send")
    entries = {e.entry_id: e for e in await rig.audit.entries()}
    assert set(entries) == {allowed.call_id, refused.call_id, held.call_id}
    first = entries[allowed.call_id]
    assert (first.action, first.subject, first.actor) == (
        "governance.tool.allowed",
        "demo.read",
        "agent:agent-analyst",
    )
    details = first.details
    assert (details["decision"], details["reason"], details["version"]) == (
        "allowed",
        "ok",
        "1.0.0",
    )
    assert (details["token_id"], details["chain"], details["on_behalf_of"]) == (
        "t-1",
        ["user:u-asha"],
        "u-asha",
    )
    assert details["policy_version"] == "spec"
    assert details["registry"] == rig.registry.fingerprint()
    assert details["masked"] == ["rows[].secret"]
    assert "pune revenue" not in str(first)  # only a digest of the arguments
    assert len(str(details["args_digest"])) == 64
    assert entries[refused.call_id].actor == "unknown:token"
    assert entries[held.call_id].action == "governance.tool.held"
    assert entries[held.call_id].details["approval_id"] == held.approval_id


async def test_every_call_is_one_span() -> None:
    rig = Rig()
    result = await rig.call(rig.token())
    (span,) = rig.spans.get_finished_spans()
    assert span.name == "governance.call"
    attributes = dict(span.attributes or {})
    assert attributes["t2s.tool"] == "demo.read"
    assert attributes["t2s.call_id"] == result.call_id
    assert (attributes["t2s.decision"], attributes["t2s.reason"]) == ("allowed", "ok")
    assert attributes["t2s.principal"] == "user:u-asha"


# ------------------------------------------------------------------ the Phase 6 gateway scenarios


class TestGatewayScenarios:
    """The exit gate's gateway scenarios. The eighth, Hermes refusing to start with
    APP_ENV=prod, is the Hermes adapter's (P6.8, Release 4)."""

    async def test_allowed_call(self) -> None:
        rig = Rig()
        assert (await rig.call(rig.token())).decision is Decision.ALLOWED

    async def test_hermes_shell_attempt(self) -> None:
        rig = Rig()
        token = rig.token(HERMES, ("demo.read",), chain=(ASHA_GRANT,))
        denied(await rig.call(token, "shell.exec", {"cmd": "cat /etc/passwd"}), Reason.UNKNOWN_TOOL)
        (entry,) = await rig.audit.entries()
        assert (entry.actor, entry.subject) == ("agent:agent-hermes", "shell.exec")

    async def test_over_scoped_delegation(self) -> None:
        rig = Rig()
        token = rig.token(AGENT, ("demo.read", "notify.send"), chain=(ASHA_GRANT,))
        denied(await rig.call(token), Reason.OVER_SCOPED_DELEGATION)

    async def test_role_denial(self) -> None:
        rig = Rig()
        denied(await rig.call(rig.token(), "demo.admin"), Reason.ROLE_DENIED)

    async def test_side_effect_held_for_approval(self) -> None:
        rig = Rig()
        result = await rig.call(rig.token(), "notify.send")
        assert result.decision is Decision.HELD
        assert rig.calls.seen == []

    async def test_budget_exhausted(self) -> None:
        rig = Rig()
        token = rig.token(budget=2)
        await rig.call(token)
        denied(await rig.call(token), Reason.BUDGET_EXHAUSTED)

    async def test_expired_token(self) -> None:
        rig = Rig()
        token = rig.token(ttl_s=1)
        rig.clock.advance(timedelta(seconds=2))
        denied(await rig.call(token), Reason.TOKEN_EXPIRED)
