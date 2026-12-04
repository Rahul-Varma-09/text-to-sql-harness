"""Approvals at ROUTE_APPROVALS (P6.10): the inbox of held tool calls and the decisions on
them. The approval service decides who may do what (approvers are people with
GOV_APPROVER_ROLES, never involved in the call; whoever made it, or an admin, may cancel);
this router only shapes it for the web app. Approving runs the call through the gateway."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue

from app.container import Container
from app.dependencies import CurrentPrincipal, get_container
from harness.core import NotFoundError, Principal, Role
from harness.governance import Approval, ApprovalStatus, Outcome, Verdict

router = APIRouter(tags=["approvals"])
Deps = Annotated[Container, Depends(get_container)]
MAX_PAGE = 200


class ApprovalView(BaseModel):
    """A held call as an approver sees it: never the token, only who asked and for whom."""

    approval_id: str
    tool: str
    tool_version: str
    arguments: dict[str, JsonValue]
    requested_by: str
    """``agent:<id>`` or ``user:<id>``."""
    on_behalf_of: str | None
    requested_at: AwareDatetime
    expires_at: AwareDatetime
    status: ApprovalStatus
    verdict: Verdict | None
    decided_by: str | None
    decided_at: AwareDatetime | None
    note: str
    outcome: Outcome | None
    can_decide: bool
    """Whether the caller may approve or reject it (four eyes, roles, still pending)."""
    can_cancel: bool


class DecisionResult(BaseModel):
    approval: ApprovalView
    message: str = ""
    """What happened when an approved call ran (or why it didn't)."""


class ApproveBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(default="", max_length=2000)


class ReasonBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=2000)


class CancelBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(default="", max_length=2000)


def _view(approval: Approval, me: Principal, container: Container) -> ApprovalView:
    request, principal = approval.request, approval.request.principal
    pending = approval.status is ApprovalStatus.PENDING
    approvers = frozenset(container.settings.governance.approver_roles)
    involved = me.subject_id in approval.involved
    return ApprovalView(
        approval_id=approval.approval_id,
        tool=request.tool,
        tool_version=request.version,
        arguments=request.arguments,
        requested_by=f"{principal.kind.value}:{principal.subject_id}",
        on_behalf_of=principal.on_behalf_of,
        requested_at=request.requested_at,
        expires_at=approval.expires_at,
        status=approval.status,
        verdict=approval.verdict,
        decided_by=approval.decided_by,
        decided_at=approval.decided_at,
        note=approval.note,
        outcome=approval.outcome,
        can_decide=pending and not involved and bool(me.roles & approvers),
        can_cancel=pending and (involved or Role.ADMIN in me.roles),
    )


async def _visible(approval_id: str, me: Principal, container: Container) -> Approval:
    """The approval, if the caller may see it: approvers and admins, and whoever made the
    call. Anyone else gets the same 404 as for a missing one."""
    approval = await container.approvals.get(approval_id)
    approvers = frozenset(container.settings.governance.approver_roles) | {Role.ADMIN}
    if not (me.roles & approvers) and me.subject_id not in approval.involved:
        raise NotFoundError(f"no approval {approval_id!r}")
    return approval


@router.get("", response_model=list[ApprovalView])
async def inbox(
    principal: CurrentPrincipal,
    container: Deps,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 50,
) -> list[ApprovalView]:
    """Pending calls the caller may decide, oldest first (empty for non-approvers)."""
    found = await container.approvals.pending(for_=principal, limit=limit)
    return [_view(a, principal, container) for a in found]


@router.get("/{approval_id}", response_model=ApprovalView)
async def detail(approval_id: str, principal: CurrentPrincipal, container: Deps) -> ApprovalView:
    return _view(await _visible(approval_id, principal, container), principal, container)


@router.post("/{approval_id}/approve", response_model=DecisionResult)
async def approve(
    approval_id: str, body: ApproveBody, principal: CurrentPrincipal, container: Deps
) -> DecisionResult:
    """Approve and run it as its caller; the result says how the run went."""
    await _visible(approval_id, principal, container)
    result = await container.gateway.approve(approval_id, principal, body.note)
    approval = await container.approvals.get(approval_id)
    return DecisionResult(approval=_view(approval, principal, container), message=result.message)


@router.post("/{approval_id}/reject", response_model=DecisionResult)
async def reject(
    approval_id: str, body: ReasonBody, principal: CurrentPrincipal, container: Deps
) -> DecisionResult:
    await _visible(approval_id, principal, container)
    approval = await container.approvals.reject(approval_id, principal, body.reason)
    return DecisionResult(approval=_view(approval, principal, container))


@router.post("/{approval_id}/cancel", response_model=DecisionResult)
async def cancel(
    approval_id: str, body: CancelBody, principal: CurrentPrincipal, container: Deps
) -> DecisionResult:
    await _visible(approval_id, principal, container)
    approval = await container.approvals.cancel(approval_id, principal, body.reason)
    return DecisionResult(approval=_view(approval, principal, container))
