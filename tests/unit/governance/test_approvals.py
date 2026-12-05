"""The approval service (P6.5): the state machine, who may decide, expiry, verdicts, and
approved calls run through the gateway."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from app.container import build_container
from harness.config import Settings, SettingsError, load_settings
from harness.core import (
    AccessDeniedError,
    ConflictError,
    FakeClock,
    InMemoryAuditLog,
    InMemoryCacheStore,
    InMemoryEventStore,
    NotFoundError,
    Principal,
    PrincipalKind,
    Role,
    VerdictDecision,
)
from harness.governance import (
    FINAL,
    ApprovalRequest,
    ApprovalService,
    ApprovalStatus,
    BudgetLedger,
    CapabilityRegistry,
    CapabilityToken,
    Decision,
    Effect,
    GatewayResult,
    Grant,
    InMemoryTokens,
    Reason,
    Tool,
    ToolContext,
    ToolContract,
    ToolGateway,
    ToolSpec,
    Verdict,
)
from harness.observability import Telemetry

REPO = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 12, 4, 10, 0, tzinfo=UTC)
TTL = 3600


def person(subject_id: str, *roles: Role) -> Principal:
    return Principal(
        subject_id=subject_id,
        kind=PrincipalKind.USER,
        display_name=subject_id,
        roles=frozenset(roles or {Role.ANALYST}),
    )


ASHA = person("u-asha", Role.ANALYST, Role.APPROVER)  # an approver, but it's her call
RAVI = person("u-ravi", Role.APPROVER)
MEERA = person("u-meera", Role.APPROVER)
VIEWER = person("u-vik", Role.VIEWER)
ROOT = person("u-root", Role.ADMIN)
AGENT = Principal(
    subject_id="agent-analyst",
    kind=PrincipalKind.AGENT,
    display_name="Analyst agent",
    roles=frozenset({Role.ANALYST, Role.APPROVER}),
    on_behalf_of="u-asha",
)


class Send(ToolContract):
    to: str
    body: str


class Sent(ToolContract):
    sent_to: str
    by: str


def _spec(version: str = "1.0.0") -> ToolSpec:
    return ToolSpec(
        name="notify.send",
        version=version,
        summary="send",
        description="send a message",
        effect=Effect.EXTERNAL,
        roles=frozenset({Role.ANALYST}),
        input_model=Send,
        output_model=Sent,
        needs_approval=True,
        budget_units=3,
        examples=({"to": "ops", "body": "x"},),
    )


class Laya:
    def __init__(self, verdict: str | None = "hold", fail: bool = False) -> None:
        self.outcome, self.fail = verdict, fail
        self.seen: list[ApprovalRequest] = []

    async def review(self, request: ApprovalRequest) -> Verdict | None:
        self.seen.append(request)
        if self.fail:
            raise RuntimeError("rules didn't load")
        if self.outcome is None:
            return None
        return Verdict(
            reviewer="laya",
            outcome=self.outcome,  # type: ignore[arg-type]
            summary="a message to the ops channel",
            rules=("external-message",),
            version="v1@abc",
            at=NOW,
        )


class Rig:
    def __init__(self, reviewer: Any = None, version: str = "1.0.0") -> None:
        self.clock = FakeClock(NOW)
        self.events = InMemoryEventStore()
        self.audit = InMemoryAuditLog()
        self.service = ApprovalService(
            self.events,
            self.audit,
            self.clock,
            ttl_s=TTL,
            approver_roles=frozenset({Role.APPROVER, Role.ADMIN}),
            reviewer=reviewer,
        )
        self.tokens = InMemoryTokens()
        self.sent: list[tuple[Send, ToolContext]] = []
        self.gateway = self.make_gateway(version)

    def make_gateway(self, version: str) -> ToolGateway:
        async def send(args: Send, ctx: ToolContext) -> Sent:
            self.sent.append((args, ctx))
            return Sent(sent_to=args.to, by=ctx.principal.subject_id)

        return ToolGateway(
            CapabilityRegistry([Tool(_spec(version), send)]),
            self.tokens,
            BudgetLedger(InMemoryCacheStore(self.clock), self.clock),
            self.service,
            self.audit,
            self.clock,
            delegation_max_depth=2,
        )

    def token(self, principal: Principal = ASHA, chain: tuple[Grant, ...] = ()) -> str:
        return self.tokens.issue(
            CapabilityToken(
                token_id=f"t-{principal.subject_id}",
                principal=principal,
                scopes=frozenset({"notify.*"}),
                budget_units=10,
                issued_at=NOW,
                expires_at=NOW + timedelta(minutes=10),
                chain=chain,
            )
        )

    async def hold(self, principal: Principal = ASHA, chain: tuple[Grant, ...] = ()) -> str:
        result = await self.gateway.call(
            self.token(principal, chain), "notify.send", {"to": "ops", "body": "hi"}
        )
        assert (result.decision, result.reason) == (Decision.HELD, Reason.APPROVAL_REQUIRED)
        assert result.approval_id is not None
        return result.approval_id

    async def status(self, approval_id: str) -> ApprovalStatus:
        return (await self.service.get(approval_id)).status


@pytest.fixture
def rig() -> Rig:
    return Rig()


def _ok(call_id: str = "call-x") -> GatewayResult:
    return GatewayResult(
        call_id=call_id, tool="notify.send", decision=Decision.ALLOWED, reason=Reason.OK
    )


# ------------------------------------------------------------------ holding


async def test_a_held_call_waits_as_pending(rig: Rig) -> None:
    approval_id = await rig.hold()
    approval = await rig.service.get(approval_id)
    assert approval.status is ApprovalStatus.PENDING
    assert approval.request.tool == "notify.send"
    assert approval.request.arguments == {"to": "ops", "body": "hi"}
    assert approval.request.principal == ASHA
    assert approval.expires_at == NOW + timedelta(seconds=TTL)
    assert (approval.verdict, approval.decided_by, approval.outcome) == (None, None, None)
    assert rig.sent == []  # nothing ran


async def test_an_unknown_approval_is_not_found(rig: Rig) -> None:
    with pytest.raises(NotFoundError):
        await rig.service.get("approval-nope")
    with pytest.raises(NotFoundError):
        await rig.service.approve("approval-nope", RAVI)


async def test_the_reviewers_verdict_is_attached_when_held() -> None:
    laya = Laya("reject")
    rig = Rig(reviewer=laya)
    approval = await rig.service.get(await rig.hold())
    assert approval.verdict is not None
    assert (approval.verdict.reviewer, approval.verdict.outcome) == ("laya", "reject")
    assert approval.verdict.rules == ("external-message",)
    assert approval.status is ApprovalStatus.PENDING  # advice only: a person decides
    assert laya.seen[0].approval_id == approval.approval_id


@pytest.mark.parametrize("laya", [Laya(None), Laya(fail=True)], ids=["no-opinion", "broken"])
async def test_no_verdict_or_a_broken_reviewer_still_holds_the_call(laya: Laya) -> None:
    rig = Rig(reviewer=laya)
    approval = await rig.service.get(await rig.hold())
    assert (approval.status, approval.verdict) == (ApprovalStatus.PENDING, None)


async def test_a_verdict_can_arrive_later(rig: Rig) -> None:
    approval_id = await rig.hold()
    verdict = Verdict(reviewer="laya", outcome=VerdictDecision.APPROVE, at=NOW)
    approval = await rig.service.attach_verdict(approval_id, verdict)
    assert approval.verdict == verdict
    await rig.service.reject(approval_id, RAVI, "not today")
    with pytest.raises(ConflictError):
        await rig.service.attach_verdict(approval_id, verdict)


# ------------------------------------------------------------------ the state machine


async def _to(rig: Rig, status: ApprovalStatus) -> str:
    """An approval brought to ``status`` the way it gets there."""
    approval_id = await rig.hold()
    if status is ApprovalStatus.APPROVED:
        await rig.service.approve(approval_id, RAVI)
    elif status is ApprovalStatus.EXECUTED:
        await rig.gateway.approve(approval_id, RAVI)
    elif status is ApprovalStatus.FAILED:
        await rig.service.approve(approval_id, RAVI)
        failed = _ok().model_copy(
            update={"decision": Decision.FAILED, "reason": Reason.TOOL_FAILED}
        )
        await rig.service.complete(approval_id, failed)
    elif status is ApprovalStatus.REJECTED:
        await rig.service.reject(approval_id, RAVI, "no")
    elif status is ApprovalStatus.CANCELLED:
        await rig.service.cancel(approval_id, ASHA)
    elif status is ApprovalStatus.EXPIRED:
        rig.clock.advance(timedelta(seconds=TTL))
    assert await rig.status(approval_id) is status
    return approval_id


@pytest.mark.parametrize("status", sorted(ApprovalStatus), ids=str)
async def test_each_state_is_reachable(rig: Rig, status: ApprovalStatus) -> None:
    await _to(rig, status)


ACTIONS = {
    "approve": lambda s, a: s.approve(a, MEERA),
    "reject": lambda s, a: s.reject(a, MEERA, "no"),
    "cancel": lambda s, a: s.cancel(a, ASHA),
}


@pytest.mark.parametrize("action", sorted(ACTIONS))
@pytest.mark.parametrize("status", sorted(FINAL | {ApprovalStatus.APPROVED}), ids=str)
async def test_only_a_pending_approval_can_be_decided(
    rig: Rig, status: ApprovalStatus, action: str
) -> None:
    approval_id = await _to(rig, status)
    with pytest.raises(ConflictError):
        await ACTIONS[action](rig.service, approval_id)
    assert await rig.status(approval_id) is status  # unchanged


@pytest.mark.parametrize(
    "status",
    sorted({ApprovalStatus.PENDING, *FINAL}),
    ids=str,
)
async def test_only_an_approved_call_can_be_completed(rig: Rig, status: ApprovalStatus) -> None:
    approval_id = await _to(rig, status)
    with pytest.raises(ConflictError, match="not approved"):
        await rig.service.complete(approval_id, _ok())


async def test_approve_then_complete(rig: Rig) -> None:
    approval_id = await rig.hold()
    request = await rig.service.approve(approval_id, RAVI, "fine")
    assert request.approval_id == approval_id
    approval = await rig.service.get(approval_id)
    assert (approval.status, approval.decided_by, approval.note) == (
        ApprovalStatus.APPROVED,
        "user:u-ravi",
        "fine",
    )
    assert approval.decided_at == NOW
    await rig.service.complete(approval_id, _ok("call-run"))
    done = await rig.service.get(approval_id)
    assert done.status is ApprovalStatus.EXECUTED
    assert done.outcome is not None
    assert (done.outcome.call_id, done.outcome.decision) == ("call-run", Decision.ALLOWED)


async def test_a_rejection_needs_a_reason(rig: Rig) -> None:
    approval_id = await rig.hold()
    with pytest.raises(ValueError, match="needs a reason"):
        await rig.service.reject(approval_id, RAVI, "  ")
    rejected = await rig.service.reject(approval_id, RAVI, "wrong channel")
    assert (rejected.status, rejected.note) == (ApprovalStatus.REJECTED, "wrong channel")


# ------------------------------------------------------------------ who decides


@pytest.mark.parametrize(
    ("who", "match"),
    [
        (ASHA, "a call you made"),  # an approver, but it's her own call
        (VIEWER, "needs one of these roles: admin, approver"),
        (AGENT, "only a person"),
    ],
    ids=["self", "not-an-approver", "an-agent"],
)
async def test_who_may_not_decide(rig: Rig, who: Principal, match: str) -> None:
    approval_id = await rig.hold()
    for decide in (
        rig.service.approve(approval_id, who),
        rig.service.reject(approval_id, who, "x"),
    ):
        with pytest.raises(AccessDeniedError, match=match):
            await decide
    assert await rig.status(approval_id) is ApprovalStatus.PENDING


async def test_nobody_approves_their_own_agents_call(rig: Rig) -> None:
    grant = Grant(
        subject_id="u-asha",
        kind=PrincipalKind.USER,
        roles=ASHA.roles,
        scopes=frozenset({"notify.*"}),
    )
    approval_id = await rig.hold(AGENT, (grant,))
    with pytest.raises(AccessDeniedError, match="on your behalf"):
        await rig.service.approve(approval_id, ASHA)
    approval = await rig.service.get(approval_id)
    assert approval.involved == {"agent-analyst", "u-asha"}
    await rig.service.approve(approval_id, RAVI)  # someone else may


async def test_an_admin_approves(rig: Rig) -> None:
    approval_id = await rig.hold()
    await rig.service.approve(approval_id, ROOT)
    assert await rig.status(approval_id) is ApprovalStatus.APPROVED


async def test_who_may_cancel(rig: Rig) -> None:
    approval_id = await rig.hold()
    with pytest.raises(AccessDeniedError, match="only whoever asked"):
        await rig.service.cancel(approval_id, RAVI)
    cancelled = await rig.service.cancel(approval_id, ASHA, "sent it myself")
    assert (cancelled.status, cancelled.note) == (ApprovalStatus.CANCELLED, "sent it myself")
    other = await rig.hold()
    assert (await rig.service.cancel(other, ROOT)).status is ApprovalStatus.CANCELLED


async def test_two_approvers_at_once_one_wins(rig: Rig) -> None:
    approval_id = await rig.hold()
    outcomes = await asyncio.gather(
        rig.service.approve(approval_id, RAVI),
        rig.service.reject(approval_id, MEERA, "no"),
        return_exceptions=True,
    )
    assert sum(isinstance(o, ConflictError) for o in outcomes) == 1
    assert await rig.status(approval_id) in (ApprovalStatus.APPROVED, ApprovalStatus.REJECTED)


async def test_a_stale_decision_is_refused(rig: Rig) -> None:
    approval_id = await rig.hold()
    stale = await rig.service.get(approval_id)
    await rig.service.reject(approval_id, RAVI, "no")
    with pytest.raises(ConflictError, match="changed meanwhile"):
        await rig.service._append(stale, rig.service._draft("approved", "u-meera", {}))


# ------------------------------------------------------------------ expiry and the inbox


async def test_an_unanswered_call_expires(rig: Rig) -> None:
    approval_id = await rig.hold()
    rig.clock.advance(timedelta(seconds=TTL - 1))
    assert await rig.status(approval_id) is ApprovalStatus.PENDING
    rig.clock.advance(timedelta(seconds=1))
    assert await rig.status(approval_id) is ApprovalStatus.EXPIRED
    with pytest.raises(ConflictError, match="expired"):
        await rig.service.approve(approval_id, RAVI)
    stream = await rig.events.read(f"approval:{approval_id}")
    assert stream[-1].type == "approval.expired"  # recorded once found


async def test_the_inbox_lists_what_each_approver_may_decide(rig: Rig) -> None:
    first = await rig.hold(ASHA)
    rig.clock.advance(timedelta(seconds=1))
    ravis_own = await rig.hold(person("u-ravi", Role.ANALYST, Role.APPROVER))
    rig.clock.advance(timedelta(seconds=1))
    decided = await rig.hold(ASHA)
    await rig.service.reject(decided, MEERA, "no")
    assert [a.approval_id for a in await rig.service.pending()] == [first, ravis_own]
    assert [a.approval_id for a in await rig.service.pending(for_=RAVI)] == [first]
    assert [a.approval_id for a in await rig.service.pending(for_=MEERA)] == [first, ravis_own]
    assert await rig.service.pending(for_=VIEWER) == []
    assert len(await rig.service.pending(limit=1)) == 1


async def test_the_inbox_closes_expired_calls(rig: Rig) -> None:
    approval_id = await rig.hold()
    rig.clock.advance(timedelta(seconds=TTL))
    assert await rig.service.pending() == []
    index = await rig.events.read("approvals:index")
    assert [(e.type, e.payload.get("status")) for e in index] == [
        ("approval.opened", None),
        ("approval.closed", "expired"),
    ]
    assert index[0].payload["approval_id"] == approval_id


# ------------------------------------------------------------------ through the gateway


async def test_an_approved_call_runs_as_its_caller(rig: Rig) -> None:
    approval_id = await rig.hold()
    result = await rig.gateway.approve(approval_id, RAVI, "go")
    assert (result.decision, result.reason) == (Decision.ALLOWED, Reason.OK)
    assert result.output == {"sent_to": "ops", "by": "u-asha"}
    assert result.approval_id == approval_id
    ((args, ctx),) = rig.sent
    assert (args.body, ctx.principal) == ("hi", ASHA)
    approval = await rig.service.get(approval_id)
    assert approval.status is ApprovalStatus.EXECUTED
    assert approval.outcome is not None
    assert approval.outcome.call_id == result.call_id
    assert result.remaining_units == 7  # charged once, when held
    (entry,) = await rig.audit.entries(action_prefix="governance.tool.allowed")
    assert entry.actor == "user:u-asha"
    assert entry.details["approved_by"] == "user:u-ravi"
    assert entry.details["approval_id"] == approval_id
    assert str(entry.details["held_call_id"]).startswith("call-")


async def test_a_refused_approver_runs_nothing(rig: Rig) -> None:
    approval_id = await rig.hold()
    with pytest.raises(AccessDeniedError):
        await rig.gateway.approve(approval_id, ASHA)
    assert rig.sent == []
    assert await rig.status(approval_id) is ApprovalStatus.PENDING


async def test_a_revoked_token_stops_the_approved_call(rig: Rig) -> None:
    approval_id = await rig.hold()
    rig.tokens.revoke("t-u-asha")
    result = await rig.gateway.approve(approval_id, RAVI)
    assert (result.decision, result.reason) == (Decision.DENIED, Reason.TOKEN_REVOKED)
    assert rig.sent == []
    approval = await rig.service.get(approval_id)
    assert approval.status is ApprovalStatus.FAILED
    assert approval.outcome is not None
    assert approval.outcome.reason == "token_revoked"


async def test_a_changed_tool_doesnt_run(rig: Rig) -> None:
    approval_id = await rig.hold()
    rig.gateway = rig.make_gateway("2.0.0")  # redeployed with a new version
    result = await rig.gateway.approve(approval_id, RAVI)
    assert (result.decision, result.reason) == (Decision.DENIED, Reason.TOOL_CHANGED)
    assert rig.sent == []
    assert await rig.status(approval_id) is ApprovalStatus.FAILED


async def test_every_step_is_audited(rig: Rig) -> None:
    rig2 = Rig(reviewer=Laya("hold"))
    approval_id = await rig2.hold()
    await rig2.gateway.approve(approval_id, RAVI, "ok")
    other = await rig2.hold()
    await rig2.service.reject(other, MEERA, "no")
    entries = list(reversed(await rig2.audit.entries(action_prefix="governance.approval")))
    assert [(e.action, e.actor, e.subject) for e in entries] == [
        ("governance.approval.requested", "user:u-asha", approval_id),
        ("governance.approval.approved", "user:u-ravi", approval_id),
        ("governance.approval.executed", "user:u-ravi", approval_id),
        ("governance.approval.requested", "user:u-asha", other),
        ("governance.approval.rejected", "user:u-meera", other),
    ]
    assert entries[0].details["verdict"] == "hold"
    assert entries[4].note == "no"


# ------------------------------------------------------------------ settings and the app


def test_the_service_needs_an_approver_role() -> None:
    with pytest.raises(ValueError, match="no approver roles"):
        ApprovalService(
            InMemoryEventStore(),
            InMemoryAuditLog(),
            FakeClock(NOW),
            ttl_s=TTL,
            approver_roles=frozenset(),
        )


def test_approval_settings(settings: Settings, telemetry: Telemetry) -> None:
    assert set(settings.governance.approver_roles) == {Role.APPROVER, Role.ADMIN}
    assert isinstance(build_container(settings, telemetry=telemetry).approvals, ApprovalService)
    env = REPO / ".env.test"
    with pytest.raises(SettingsError, match="GOV_APPROVER_ROLES: Input should be"):
        load_settings(env, environ={"GOV_APPROVER_ROLES": "approver,overlord"})
    with pytest.raises(SettingsError, match="GOV_APPROVER_ROLES"):
        load_settings(env, environ={"GOV_APPROVER_ROLES": ""})
