"""The approval service (P6.5): calls the gateway held for a person, and what became of them.

Each held call is a small state machine, stored as an event stream (``approval:<id>``) in the
event store, so every step is durable, ordered and attributable, and two people deciding at
once can't both win (the second append fails its expected sequence number)::

    pending ──approve──▶ approved ──(the gateway runs it)──▶ executed | failed
       │
       ├──reject──▶ rejected        (an approver, with a reason)
       ├──cancel──▶ cancelled       (whoever asked for it)
       └──(GOV_APPROVAL_TTL_S passes)──▶ expired

Only ``pending`` moves; everything else is final apart from ``approved``, which the gateway
completes right after. Who decides:

- an approver is a **person** holding one of GOV_APPROVER_ROLES;
- **four eyes**: nobody approves or rejects a call they made, or one an agent made for them
  (the caller, the user it acts for and every delegator are excluded).

A reviewer (Laya, P7.7) may attach a **verdict** when the call is held, or later. In this
release the verdict is advice shown to the approver; it never decides by itself.

An index stream (``approvals:index``) records which approvals are open, so the inbox reads
only those. Every step is also an audit entry (``governance.approval.<step>``).
"""

import logging
from collections.abc import Sequence
from datetime import timedelta
from enum import StrEnum
from typing import Protocol, runtime_checkable
from uuid import uuid4

from pydantic import AwareDatetime, JsonValue, PositiveInt

from harness.core import (
    NEW_STREAM,
    AccessDeniedError,
    AuditEntry,
    AuditLog,
    Clock,
    ConcurrencyConflictError,
    ConflictError,
    CoreModel,
    Event,
    EventDraft,
    EventStore,
    NotFoundError,
    Principal,
    PrincipalKind,
    Role,
    VerdictDecision,
    mask_pii,
)
from harness.governance.gateway import ApprovalRequest, Decision, GatewayResult

log = logging.getLogger(__name__)

STREAM_PREFIX = "approval:"
INDEX_STREAM = "approvals:index"
AUDIT_ACTION = "governance.approval"
GATEWAY_ACTOR = "gateway"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    """Approved; the gateway is running it."""
    EXECUTED = "executed"
    FAILED = "failed"
    """Approved, but it didn't run to completion (a revoked token, a changed tool, an error)."""
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


FINAL = frozenset(
    {
        ApprovalStatus.EXECUTED,
        ApprovalStatus.FAILED,
        ApprovalStatus.REJECTED,
        ApprovalStatus.CANCELLED,
        ApprovalStatus.EXPIRED,
    }
)


class Verdict(CoreModel):
    """A reviewer's opinion of a held call (Laya's, from P7.7): advice for the approver."""

    reviewer: str
    outcome: VerdictDecision
    """approve, hold (a person should look closely) or reject: Laya's words for findings too."""
    summary: str = ""
    reasons: tuple[str, ...] = ()
    rules: tuple[str, ...] = ()
    """The ids of the rules that decided."""
    version: str = ""
    """The reviewer's ruleset version, so the verdict can be traced to its rules."""
    at: AwareDatetime


@runtime_checkable
class ApprovalReviewer(Protocol):
    async def review(self, request: ApprovalRequest) -> Verdict | None:
        """A verdict on ``request``, or None when the reviewer has nothing to say about it."""
        ...


class NoReviewer:
    """No verdicts: the default until Laya (P7.7)."""

    async def review(self, request: ApprovalRequest) -> Verdict | None:
        return None


class Outcome(CoreModel):
    """How an approved call went: the gateway's decision, never the tool's output."""

    call_id: str
    decision: Decision
    reason: str
    message: str = ""


class Approval(CoreModel):
    request: ApprovalRequest
    status: ApprovalStatus
    expires_at: AwareDatetime
    verdict: Verdict | None = None
    decided_by: str | None = None
    """``user:<id>`` of whoever approved, rejected or cancelled it."""
    decided_at: AwareDatetime | None = None
    note: str = ""
    """The approver's note, or the reason for a rejection or cancellation."""
    outcome: Outcome | None = None
    seq: int
    """The stream position this state was read at (each change must follow it)."""

    @property
    def approval_id(self) -> str:
        return self.request.approval_id

    @property
    def involved(self) -> frozenset[str]:
        """Who made the call: the caller, the user it acts for, every delegator."""
        principal = self.request.principal
        ids = {principal.subject_id, *(g.subject_id for g in self.request.claims.chain)}
        if principal.on_behalf_of:
            ids.add(principal.on_behalf_of)
        return frozenset(ids)


def _actor(principal: Principal) -> str:
    return f"{principal.kind.value}:{principal.subject_id}"


def _fold(events: Sequence[Event]) -> Approval:
    first = events[0]
    request = ApprovalRequest.model_validate(first.payload["request"])
    state: dict[str, object] = {
        "request": request,
        "status": ApprovalStatus.PENDING,
        "expires_at": first.payload["expires_at"],
    }
    for event in events[1:]:
        step = event.type.removeprefix("approval.")
        payload = event.payload
        if step == "reviewed":
            state["verdict"] = Verdict.model_validate(payload["verdict"])
        elif step in ("executed", "failed"):
            state["status"] = ApprovalStatus(step)
            state["outcome"] = Outcome.model_validate(payload["outcome"])
        else:
            state["status"] = ApprovalStatus(step)
            if step != "expired":
                state |= {
                    "decided_by": payload["by"],
                    "decided_at": event.occurred_at,
                    "note": payload.get("note", ""),
                }
    return Approval.model_validate({**state, "seq": events[-1].seq})


class ApprovalService:
    """The ``ApprovalQueue`` the gateway holds calls in, and the approvers' inbox."""

    def __init__(
        self,
        events: EventStore,
        audit: AuditLog,
        clock: Clock,
        *,
        ttl_s: PositiveInt,
        approver_roles: frozenset[Role],
        reviewer: ApprovalReviewer | None = None,
    ) -> None:
        if not approver_roles:
            raise ValueError("someone must be able to approve: no approver roles given")
        self._events = events
        self._audit = audit
        self._clock = clock
        self._ttl = timedelta(seconds=ttl_s)
        self._approver_roles = approver_roles
        self._reviewer = reviewer or NoReviewer()

    # ------------------------------------------------------------------ holding a call

    async def request(self, request: ApprovalRequest) -> None:
        now = self._clock.now()
        drafts = [
            self._draft(
                "requested",
                request.principal.subject_id,
                {
                    "request": request.model_dump(mode="json"),
                    "expires_at": (now + self._ttl).isoformat(),
                },
            )
        ]
        verdict = await self._review(request)
        if verdict is not None:
            drafts.append(
                self._draft(
                    "reviewed", verdict.reviewer, {"verdict": verdict.model_dump(mode="json")}
                )
            )
        await self._events.append(self._stream(request.approval_id), drafts, NEW_STREAM)
        await self._events.append(
            INDEX_STREAM,
            [self._draft("opened", GATEWAY_ACTOR, {"approval_id": request.approval_id})],
        )
        details: dict[str, JsonValue] = {"tool": request.tool, "call_id": request.call_id}
        if verdict is not None:
            details["verdict"] = verdict.outcome
        await self._record("requested", _actor(request.principal), request.approval_id, details)

    async def _review(self, request: ApprovalRequest) -> Verdict | None:
        try:
            return await self._reviewer.review(request)
        except Exception:  # a broken reviewer never loses the held call
            log.exception("the reviewer failed on approval %s", request.approval_id)
            return None

    async def attach_verdict(self, approval_id: str, verdict: Verdict) -> Approval:
        """A verdict reached after the call was held (a reviewer that runs on its own)."""
        approval = await self._pending(approval_id)
        payload: dict[str, JsonValue] = {"verdict": verdict.model_dump(mode="json")}
        await self._append(approval, self._draft("reviewed", verdict.reviewer, payload))
        await self._record("reviewed", verdict.reviewer, approval_id, {"verdict": verdict.outcome})
        return await self.get(approval_id)

    # ------------------------------------------------------------------ reading

    async def get(self, approval_id: str) -> Approval:
        events = await self._events.read(self._stream(approval_id))
        if not events:
            raise NotFoundError(f"no approval {approval_id!r}")
        approval = _fold(events)
        if approval.status is ApprovalStatus.PENDING and self._clock.now() >= approval.expires_at:
            return approval.model_copy(update={"status": ApprovalStatus.EXPIRED})
        return approval

    async def pending(self, *, for_: Principal | None = None, limit: int = 100) -> list[Approval]:
        """Open approvals, oldest first; with ``for_``, only those that person may decide.
        Approvals found expired are closed on the way."""
        found: list[Approval] = []
        for approval_id in await self._open_ids():
            approval = await self.get(approval_id)
            if approval.status is ApprovalStatus.EXPIRED:
                await self._expire(approval_id)
                continue
            if approval.status is not ApprovalStatus.PENDING:
                continue
            if for_ is not None and not self._may_decide(approval, for_):
                continue
            found.append(approval)
            if len(found) >= limit:
                break
        return found

    async def _open_ids(self) -> list[str]:
        open_ids: dict[str, None] = {}
        for event in await self._events.read(INDEX_STREAM):
            approval_id = str(event.payload["approval_id"])
            if event.type == "approval.opened":
                open_ids[approval_id] = None
            else:
                open_ids.pop(approval_id, None)
        return list(open_ids)

    # ------------------------------------------------------------------ deciding

    async def approve(self, approval_id: str, by: Principal, note: str = "") -> ApprovalRequest:
        approval = await self._pending(approval_id)
        self._check_decider(approval, by)
        await self._decide(approval, "approved", by, note, close=False)
        return approval.request

    async def reject(self, approval_id: str, by: Principal, reason: str) -> Approval:
        if not reason.strip():
            raise ValueError("a rejection needs a reason")
        approval = await self._pending(approval_id)
        self._check_decider(approval, by)
        await self._decide(approval, "rejected", by, reason, close=True)
        return await self.get(approval_id)

    async def cancel(self, approval_id: str, by: Principal, reason: str = "") -> Approval:
        """Withdraw a held call: whoever made it (or the user it acts for), or an admin."""
        approval = await self._pending(approval_id)
        if by.subject_id not in approval.involved and Role.ADMIN not in by.roles:
            raise AccessDeniedError("only whoever asked for it, or an admin, can cancel it")
        await self._decide(approval, "cancelled", by, reason, close=True)
        return await self.get(approval_id)

    async def complete(self, approval_id: str, result: GatewayResult) -> None:
        approval = await self.get(approval_id)
        if approval.status is not ApprovalStatus.APPROVED:
            raise ConflictError(f"approval {approval_id!r} is {approval.status}, not approved")
        step = "executed" if result.decision is Decision.ALLOWED else "failed"
        outcome = Outcome(
            call_id=result.call_id,
            decision=result.decision,
            reason=result.reason.value,
            message=result.message,
        )
        payload: dict[str, JsonValue] = {"outcome": outcome.model_dump(mode="json")}
        await self._append(approval, self._draft(step, GATEWAY_ACTOR, payload))
        await self._close(approval_id, step)
        await self._record(
            step,
            approval.decided_by or GATEWAY_ACTOR,
            approval_id,
            {"tool": approval.request.tool, "call_id": result.call_id, "reason": outcome.reason},
            note=mask_pii(result.message),  # errors may echo arguments (P10.6)
        )

    def _may_decide(self, approval: Approval, by: Principal) -> bool:
        return (
            by.kind is PrincipalKind.USER
            and bool(by.roles & self._approver_roles)
            and by.subject_id not in approval.involved
        )

    def _check_decider(self, approval: Approval, by: Principal) -> None:
        if by.kind is not PrincipalKind.USER:
            raise AccessDeniedError("only a person can approve or reject a held call")
        if not by.roles & self._approver_roles:
            roles = ", ".join(sorted(r.value for r in self._approver_roles))
            raise AccessDeniedError(f"approving or rejecting needs one of these roles: {roles}")
        if by.subject_id in approval.involved:
            raise AccessDeniedError(
                "you can't approve or reject a call you made, or one made on your behalf"
            )

    async def _pending(self, approval_id: str) -> Approval:
        approval = await self.get(approval_id)
        if approval.status is ApprovalStatus.EXPIRED:
            await self._expire(approval_id)
            raise ConflictError(f"approval {approval_id!r} expired at {approval.expires_at}")
        if approval.status is not ApprovalStatus.PENDING:
            raise ConflictError(f"approval {approval_id!r} is already {approval.status}")
        return approval

    async def _decide(
        self, approval: Approval, step: str, by: Principal, note: str, *, close: bool
    ) -> None:
        payload: dict[str, JsonValue] = {"by": _actor(by), "note": note}
        await self._append(approval, self._draft(step, by.subject_id, payload))
        if close:
            await self._close(approval.approval_id, step)
        await self._record(
            step, _actor(by), approval.approval_id, {"tool": approval.request.tool}, note=note
        )

    async def _expire(self, approval_id: str) -> None:
        approval = _fold(await self._events.read(self._stream(approval_id)))
        if approval.status is not ApprovalStatus.PENDING:
            return
        try:
            await self._append(approval, self._draft("expired", GATEWAY_ACTOR, {}))
        except ConflictError:
            return  # someone else recorded it (or decided it) first
        await self._close(approval_id, "expired")
        await self._record("expired", GATEWAY_ACTOR, approval_id, {"tool": approval.request.tool})

    # ------------------------------------------------------------------ storage

    async def _append(self, approval: Approval, draft: EventDraft) -> None:
        try:
            await self._events.append(self._stream(approval.approval_id), [draft], approval.seq)
        except ConcurrencyConflictError as exc:
            raise ConflictError(
                f"approval {approval.approval_id!r} changed meanwhile; reload it"
            ) from exc

    async def _close(self, approval_id: str, status: str) -> None:
        payload: dict[str, JsonValue] = {"approval_id": approval_id, "status": status}
        await self._events.append(INDEX_STREAM, [self._draft("closed", GATEWAY_ACTOR, payload)])

    def _draft(self, step: str, actor_id: str, payload: dict[str, JsonValue]) -> EventDraft:
        return EventDraft(
            type=f"approval.{step}",
            actor_id=actor_id,
            occurred_at=self._clock.now(),
            payload=payload,
        )

    @staticmethod
    def _stream(approval_id: str) -> str:
        return f"{STREAM_PREFIX}{approval_id}"

    async def _record(
        self,
        step: str,
        actor: str,
        approval_id: str,
        details: dict[str, JsonValue],
        note: str = "",
    ) -> None:
        await self._audit.record(
            AuditEntry(
                entry_id=uuid4().hex,
                at=self._clock.now(),
                actor=actor,
                action=f"{AUDIT_ACTION}.{step}",
                subject=approval_id,
                details=details,
                note=note,
            )
        )
