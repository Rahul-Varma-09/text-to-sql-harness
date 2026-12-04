"""Administration at ROUTE_ADMIN (P6.10), for admins: the tool policy in force, the tool
tokens issued (and revoking them), the kill switch, audit search, and the task board with
its live stream. Users and roles stay with the auth router (ROUTE_AUTH)."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue

from app.container import Container
from app.dependencies import get_container, require_roles
from harness.core import AuditEntry, NotFoundError, Principal, Role, TaskStatus
from harness.governance import FilePolicy, KillSwitch
from harness.memory import BoardTask

router = APIRouter(tags=["admin"])
Admin = Annotated[Principal, Depends(require_roles(Role.ADMIN))]
Deps = Annotated[Container, Depends(get_container)]
MAX_PAGE = 500
TOKEN_ACTIONS = "governance.token."  # noqa: S105 - an audit action prefix, not a secret
HEARTBEAT_S = 15.0
"""A comment line on the task stream this often, so proxies keep it open."""
STREAM_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}

TokenState = Literal["active", "expired", "revoked", "killed"]


# ------------------------------------------------------------------ policy


class PolicyView(BaseModel):
    version: str
    """``v<declared>@<content hash>``: what every decision records."""
    file: str
    default: Literal["deny", "allow"]
    document: dict[str, JsonValue]
    """The rules and clear rules as loaded (``in`` limits keep their YAML name)."""


@router.get("/policy", response_model=PolicyView)
async def policy(_: Admin, container: Deps) -> PolicyView:
    loaded = container.gateway.policy
    if not isinstance(loaded, FilePolicy):
        raise NotFoundError("no policy file is in force")
    return PolicyView(
        version=loaded.version,
        file=container.settings.governance.policy_file,
        default=loaded.default,
        document=loaded.document.model_dump(mode="json", by_alias=True),
    )


# ------------------------------------------------------------------ tokens and the kill switch


class TokenView(BaseModel):
    token_id: str
    principal: str
    scopes: list[str]
    budget_units: int
    depth: int
    lineage: list[str]
    issued_by: str
    issued_at: AwareDatetime
    expires_at: AwareDatetime
    state: TokenState


class TokensView(BaseModel):
    tokens: list[TokenView]
    kill_switch: KillSwitch


class ReasonBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=1, max_length=2000)


def _state(entry: AuditEntry, revoked: set[str], switch: KillSwitch, now: datetime) -> TokenState:
    lineage = [str(t) for t in entry.details.get("lineage") or []]  # type: ignore[union-attr]
    if {entry.subject, *lineage} & revoked:
        return "revoked"
    if switch.cutoff is not None and entry.at <= switch.cutoff:
        return "killed"
    expires = datetime.fromisoformat(str(entry.details["expires_at"]))
    return "expired" if expires <= now else "active"


@router.get("/tokens", response_model=TokensView)
async def tokens(
    _: Admin, container: Deps, limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 100
) -> TokensView:
    """The newest tool tokens issued, with what became of them (from the audit trail: the
    tokens themselves are never stored)."""
    issued = await container.stores.audit.entries(
        action_prefix=f"{TOKEN_ACTIONS}issued", limit=limit
    )
    revocations = await container.stores.audit.entries(
        action_prefix=f"{TOKEN_ACTIONS}revoked", limit=MAX_PAGE
    )
    revoked = {e.subject for e in revocations}
    switch = await container.tool_tokens.kill_switch()
    now = container.clock.now()
    views = [
        TokenView(
            token_id=e.subject,
            principal=str(e.details["principal"]),
            scopes=[str(s) for s in e.details.get("scopes") or []],  # type: ignore[union-attr]
            budget_units=int(str(e.details["budget_units"])),
            depth=int(str(e.details.get("depth", 0))),
            lineage=[str(t) for t in e.details.get("lineage") or []],  # type: ignore[union-attr]
            issued_by=e.actor,
            issued_at=e.at,
            expires_at=datetime.fromisoformat(str(e.details["expires_at"])),
            state=_state(e, revoked, switch, now),
        )
        for e in issued
    ]
    return TokensView(tokens=views, kill_switch=switch)


@router.post("/tokens/{token_id}/revoke", status_code=204)
async def revoke(token_id: str, body: ReasonBody, admin: Admin, container: Deps) -> None:
    """Refuse the token, and every token delegated from it, everywhere, from now on."""
    await container.tool_tokens.revoke(token_id, by=admin, reason=body.reason)


@router.get("/kill-switch", response_model=KillSwitch)
async def kill_switch(_: Admin, container: Deps) -> KillSwitch:
    return await container.tool_tokens.kill_switch()


@router.post("/kill-switch", response_model=KillSwitch)
async def engage(body: ReasonBody, admin: Admin, container: Deps) -> KillSwitch:
    """Refuse every tool token issued until now; agents need new ones to run again."""
    return await container.tool_tokens.engage_kill_switch(by=admin, reason=body.reason)


# ------------------------------------------------------------------ audit


@router.get("/audit", response_model=list[AuditEntry])
async def audit(
    _: Admin,
    container: Deps,
    action: Annotated[str | None, Query(max_length=200)] = None,
    subject: Annotated[str | None, Query(max_length=500)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 100,
) -> list[AuditEntry]:
    """Newest first; ``action`` matches the start of the action (``governance.tool``)."""
    found = await container.stores.audit.entries(
        action_prefix=action or None, subject=subject or None, limit=limit
    )
    return list(found)


# ------------------------------------------------------------------ the task board


class TaskDetail(BaseModel):
    task: BoardTask
    children: list[BoardTask]


@router.get("/tasks", response_model=list[BoardTask])
async def tasks(admin: Admin, container: Deps, status: TaskStatus | None = None) -> list[BoardTask]:
    return container.task_board.tasks(for_=admin, status=status)


@router.get("/tasks/{task_id}", response_model=TaskDetail)
async def task(task_id: UUID, admin: Admin, container: Deps) -> TaskDetail:
    board = container.task_board
    return TaskDetail(task=board.get(task_id, for_=admin), children=list(board.children(task_id)))


def _frame(kind: str, data: str) -> str:
    return f"event: {kind}\ndata: {data}\n\n"


@router.post(
    "/tasks/stream",
    response_class=StreamingResponse,
    responses={200: {"content": {"text/event-stream": {}}}},
)
async def stream(admin: Admin, container: Deps) -> StreamingResponse:
    """Server-sent events: ``snapshot`` (every task on the board, newest first), then a
    ``task`` event each time one changes, and a comment line every HEARTBEAT_S. POST, so a
    browser reads it with ``fetch`` and its bearer token, like the ask stream."""
    board = container.task_board

    async def frames() -> AsyncIterator[str]:
        async with board.subscribe() as updates:
            snapshot = [t.model_dump(mode="json") for t in board.tasks(for_=admin)]
            yield _frame("snapshot", _json(snapshot))
            pending = asyncio.ensure_future(anext(updates))
            try:
                while True:
                    done, _ = await asyncio.wait({pending}, timeout=HEARTBEAT_S)
                    if not done:
                        yield ": keep-alive\n\n"
                        continue
                    update = pending.result()
                    pending = asyncio.ensure_future(anext(updates))
                    yield _frame("task", update.model_dump_json())
            finally:
                pending.cancel()

    return StreamingResponse(frames(), media_type="text/event-stream", headers=STREAM_HEADERS)


def _json(value: object) -> str:
    return json.dumps(value, separators=(",", ":"))
