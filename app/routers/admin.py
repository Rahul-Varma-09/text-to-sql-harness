"""Administration at ROUTE_ADMIN (P6.10), for admins: the tool policy in force, the tool
tokens issued (and revoking them), the kill switch, audit search, and the task board with
its live stream; the skills registry (P9.9: versions, eval scores, promote, roll back,
withdraw). Users and roles stay with the auth router (ROUTE_AUTH)."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import date, datetime, timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, JsonValue

from app.agents import AgentRoster, agent_roster
from app.container import Container
from app.dependencies import get_container, require_roles
from harness.configuration import ConfigurationView, SettingChange, SettingView
from harness.core import AuditEntry, NotFoundError, Principal, Role, SkillStatus, TaskStatus
from harness.governance import FilePolicy, KillSwitch
from harness.infra import InfraReport
from harness.memory import BoardTask
from harness.observability import CostReport
from harness.skills import SkillSummary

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


# ------------------------------------------------------------------ infrastructure


@router.get("/infra", response_model=InfraReport)
async def infra(_: Admin, container: Deps) -> InfraReport:
    """Probe every component this deployment uses, all at once, each within
    INFRA_PROBE_TIMEOUT_S. A component that is down is reported, never raised."""
    return await container.infra_monitor().check()


# ------------------------------------------------------------------ agents


@router.get("/agents", response_model=AgentRoster)
async def agents(_: Admin, container: Deps) -> AgentRoster:
    """Every agent this deployment runs: skill, tools, delegates and per-task budgets. Their
    tasks are on the task board (``/tasks``, ``/tasks/stream``)."""
    return agent_roster(container)


# ------------------------------------------------------------------ configuration

SETTING_KEY = r"^[A-Z][A-Z0-9_]*$"


class SettingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(max_length=2000)
    """As it would be written in .env: ``true``, ``15000``, ``a,b``; empty for none."""
    note: str = Field(default="", max_length=500)


class SettingReset(BaseModel):
    model_config = ConfigDict(extra="forbid")

    note: str = Field(default="", max_length=500)


@router.get("/config", response_model=ConfigurationView)
async def configuration(_: Admin, container: Deps) -> ConfigurationView:
    """Every tunable setting by category: .env's value, the value saved here, the value
    this process runs with, and whether a restart is pending."""
    return await container.configuration.view()


@router.get("/config/history", response_model=list[SettingChange])
async def configuration_history(
    _: Admin,
    container: Deps,
    key: Annotated[str | None, Query(pattern=SETTING_KEY, max_length=100)] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE)] = 100,
) -> list[SettingChange]:
    """Changes newest first, optionally for one key."""
    return await container.configuration.history(key, limit)


@router.put("/config/{key}", response_model=SettingView)
async def save_setting(
    admin: Admin,
    container: Deps,
    key: Annotated[str, Path(pattern=SETTING_KEY, max_length=100)],
    body: SettingUpdate,
) -> SettingView:
    """Save a value (validated as .env's would be; 422 names the problem). It applies when
    the API and workers next start."""
    return await container.configuration.set(key, body.value, admin, body.note)


@router.post("/config/{key}/reset", response_model=SettingView)
async def reset_setting(
    admin: Admin,
    container: Deps,
    key: Annotated[str, Path(pattern=SETTING_KEY, max_length=100)],
    body: SettingReset,
) -> SettingView:
    """Drop the saved value: .env's applies from the next start."""
    return await container.configuration.reset(key, admin, body.note)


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


# ------------------------------------------------------------------ skills


class SkillVersionView(BaseModel):
    """A version without its text (``GET /skills/{name}/{version}`` has it)."""

    version: str
    content_hash: str
    description: str
    status: SkillStatus
    registered_at: AwareDatetime
    registered_by: str
    activated_at: AwareDatetime | None
    retired_at: AwareDatetime | None
    eval_scores: dict[str, float]
    evaluated_at: AwareDatetime | None
    eval_run: str


class SkillView(BaseModel):
    name: str
    active: str | None
    """The active version's number."""
    in_use: str | None
    """``name@version`` this API process's pipeline and agents work with now (it follows the
    active version on start-up and after each change made here); None for a skill no slot uses."""
    versions: list[SkillVersionView]
    """Newest registered first."""


class SkillsView(BaseModel):
    promote_metric: str
    promote_tolerance: float
    skills: list[SkillView]


class SkillContent(SkillVersionView):
    name: str
    content: str


class PromoteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: str = Field(min_length=1)
    note: str = Field(default="", max_length=2000)
    force: bool = False
    """Promote past the eval gate; needs a note."""


class NoteBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str = Field(default="", max_length=2000)


class WithdrawBody(NoteBody):
    version: str = Field(min_length=1)


def _version_view(v: object) -> SkillVersionView:
    return SkillVersionView.model_validate(v, from_attributes=True)


async def _skills(container: Container) -> SkillsView:
    registry = container.skills_registry
    in_use = {slot.name: slot.ref for slot in container.skill_slots.values()}

    def view(summary: SkillSummary) -> SkillView:
        ordered = sorted(summary.versions, key=lambda v: v.registered_at, reverse=True)
        return SkillView(
            name=summary.name,
            active=summary.active.version if summary.active else None,
            in_use=in_use.get(summary.name),
            versions=[_version_view(v) for v in ordered],
        )

    catalog = sorted(await registry.catalog(), key=lambda s: s.name)
    return SkillsView(
        promote_metric=registry.promote_metric,
        promote_tolerance=registry.promote_tolerance,
        skills=[view(s) for s in catalog],
    )


@router.get("/skills", response_model=SkillsView)
async def skills(_: Admin, container: Deps) -> SkillsView:
    return await _skills(container)


@router.get("/skills/{name}/{version}", response_model=SkillContent)
async def skill(name: str, version: str, _: Admin, container: Deps) -> SkillContent:
    found = await container.skills_registry.get(name, version)
    return SkillContent.model_validate(found, from_attributes=True)


@router.post("/skills/{name}/promote", response_model=SkillsView)
async def promote(name: str, body: PromoteBody, admin: Admin, container: Deps) -> SkillsView:
    """Make a candidate (or retired) version active; refused (409) below the eval gate
    unless forced with a note."""
    await container.skills_registry.promote(
        name, body.version, by=admin.subject_id, note=body.note, force=body.force
    )
    await container.refresh_skills()
    return await _skills(container)


@router.post("/skills/{name}/rollback", response_model=SkillsView)
async def rollback(name: str, body: NoteBody, admin: Admin, container: Deps) -> SkillsView:
    """Take the active version out; the one active before it is active again."""
    await container.skills_registry.rollback(name, by=admin.subject_id, note=body.note)
    await container.refresh_skills()
    return await _skills(container)


@router.post("/skills/{name}/withdraw", response_model=SkillsView)
async def withdraw(name: str, body: WithdrawBody, admin: Admin, container: Deps) -> SkillsView:
    """A candidate that will never be promoted."""
    await container.skills_registry.withdraw(
        name, body.version, by=admin.subject_id, note=body.note
    )
    return await _skills(container)


def _json(value: object) -> str:
    return json.dumps(value, separators=(",", ":"))


# ------------------------------------------------------------------ costs (P10.5)

MAX_COST_DAYS = 92
"""The longest span one cost report folds (a quarter): each day is one stream to read."""


@router.get("/costs", response_model=CostReport)
async def costs(
    _: Admin,
    container: Deps,
    start: Annotated[date | None, Query(alias="from")] = None,
    end: Annotated[date | None, Query(alias="to")] = None,
) -> CostReport:
    """LLM spend by day, lane, model and user, with today's budgets: the cost dashboard's
    data (P10.8). Defaults to the last 7 days, today included (UTC)."""
    today = container.clock.now().date()
    end = end or today
    start = start or end - timedelta(days=6)
    if end < start or (end - start).days >= MAX_COST_DAYS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            f"from must not come after to, and at most {MAX_COST_DAYS} days apart",
        )
    return await container.costs.report(start, end)


def costs_path() -> str:
    """The cost report's path under ROUTE_ADMIN, as routed here (the load runner reads it)."""
    return next(r.path for r in router.routes if isinstance(r, APIRoute) and r.endpoint is costs)
