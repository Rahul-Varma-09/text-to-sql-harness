"""The governed wrapper (P6.7): the only way to start a task. It decides who may start what
and gives every task a token of its own, so no task ever runs ungoverned.

``submit(envelope, token)`` takes the submitter's capability token and:

1. verifies it (revoked, expired, forged: refused);
2. checks the kind is one the orchestrator runs and the envelope's scopes are within the
   token's (a task never gets more tools than whoever started it);
3. for a child task (``parent_task_id``): the parent is running, the token is the parent's
   task token, the depth is the parent's plus one (at most GOV_DELEGATION_MAX_DEPTH) and the
   budget fits within the parent's;
4. carves the task's token: **narrowed** from the submitter's when the task runs as the
   submitter, **delegated** when it runs as an agent (the gateway then checks the agent acts
   for the chain's user), and always for an agent's child task, even one of its own kind, so
   each level of agents is one more delegation (P9.6: GOV_DELEGATION_MAX_DEPTH counts user ->
   agent -> sub-agent). Its budget is the envelope's ``max_tool_units`` (else
   ORCH_TOOL_UNITS, capped at what the submitter has); it expires at the envelope's deadline
   at the latest. Revoking the submitter's token revokes the task's;
5. hands envelope and token to the orchestrator, and audits it.

``cancel`` is for whoever the task runs as or for, or an admin; it also revokes the task's
token, so a call already on its way is refused at the gateway.
"""

import math
from uuid import UUID

from pydantic import JsonValue, PositiveInt, SecretStr

from harness.core import (
    AccessDeniedError,
    AuditEntry,
    AuditLog,
    Clock,
    ConflictError,
    NotFoundError,
    Orchestrator,
    Principal,
    PrincipalKind,
    Role,
    TaskEnvelope,
    TaskRun,
    TaskStatus,
    TaskToken,
)
from harness.governance import CapabilityToken, TokenError, TokenService, within

AUDIT_ACTION = "orchestration.task"


def _actor(principal: Principal) -> str:
    return f"{principal.kind.value}:{principal.subject_id}"


class GovernedOrchestrator:
    def __init__(
        self,
        inner: Orchestrator,
        tokens: TokenService,
        audit: AuditLog,
        clock: Clock,
        *,
        default_tool_units: PositiveInt,
        max_depth: int,
    ) -> None:
        self._inner = inner
        self._tokens = tokens
        self._audit = audit
        self._clock = clock
        self._default_units = default_tool_units
        self._max_depth = max_depth

    @property
    def inner(self) -> Orchestrator:
        return self._inner

    def kinds(self) -> frozenset[str]:
        return self._inner.kinds()

    async def submit(self, envelope: TaskEnvelope, token: str) -> TaskRun:
        held = await self._held(token)
        if envelope.kind not in self._inner.kinds():
            raise ValueError(f"no task kind {envelope.kind!r} to run")
        if not within(frozenset(envelope.scopes), held.scopes):
            raise AccessDeniedError("a task can't be given tools its submitter's token lacks")
        if envelope.parent_task_id is not None:
            await self._check_child(envelope, envelope.parent_task_id, held)
        task_token = await self._carve(envelope, token, held)
        run = await self._inner.submit(envelope, task_token)
        details: dict[str, JsonValue] = {
            "kind": envelope.kind,
            "runs_as": _actor(envelope.principal),
            "scopes": list[JsonValue](sorted(envelope.scopes)),
            "token_id": task_token.token_id,
            "depth": envelope.delegation_depth,
        }
        if envelope.parent_task_id is not None:
            details["parent_task_id"] = str(envelope.parent_task_id)
        await self._record("submitted", _actor(held.principal), envelope.task_id, details)
        return run

    async def get(self, task_id: UUID) -> TaskRun:
        return await self._inner.get(task_id)

    async def wait(self, task_id: UUID, timeout_s: float) -> TaskRun:
        return await self._inner.wait(task_id, timeout_s)

    async def cancel(self, task_id: UUID, by: Principal, reason: str = "") -> TaskRun:
        run = await self._inner.get(task_id)
        principal = run.envelope.principal
        if (
            by.subject_id not in {principal.subject_id, principal.on_behalf_of}
            and Role.ADMIN not in by.roles
        ):
            raise AccessDeniedError(
                "only whoever the task runs as or for, or an admin, can stop it"
            )
        run = await self._inner.cancel(task_id, by)
        await self._tokens.revoke(run.token_id, by=by, reason=reason or "task cancelled")
        await self._record("cancelled", _actor(by), task_id, {"kind": run.envelope.kind}, reason)
        return run

    # ------------------------------------------------------------------ the checks

    async def _held(self, token: str) -> CapabilityToken:
        try:
            held = await self._tokens.verify(token)
        except TokenError as exc:
            raise AccessDeniedError(f"the token can't be used: {exc}") from exc
        if held.expires_at <= self._clock.now():
            raise AccessDeniedError("the token has expired")
        return held

    async def _check_child(
        self, envelope: TaskEnvelope, parent_id: UUID, held: CapabilityToken
    ) -> None:
        try:
            parent = await self._inner.get(parent_id)
        except NotFoundError as exc:
            raise ValueError(f"no parent task {parent_id}") from exc
        if parent.status is not TaskStatus.RUNNING:
            raise ConflictError(f"the parent task is {parent.status}, not running")
        if held.token_id != parent.token_id:
            raise AccessDeniedError("a child task is started with its parent task's token")
        if envelope.delegation_depth != parent.envelope.delegation_depth + 1:
            raise ValueError("a child task's depth is its parent's plus one")
        if envelope.delegation_depth > self._max_depth:
            raise AccessDeniedError(
                f"tasks may be nested at most {self._max_depth} deep (GOV_DELEGATION_MAX_DEPTH)"
            )
        if not envelope.budget.fits_within(parent.envelope.budget):
            raise AccessDeniedError("a child task's budget must fit within its parent's")

    async def _carve(self, envelope: TaskEnvelope, token: str, held: CapabilityToken) -> TaskToken:
        units = envelope.budget.max_tool_units or min(self._default_units, held.budget_units)
        ttl_s: int | None = None
        if envelope.budget.deadline is not None:
            left = (envelope.budget.deadline - self._clock.now()).total_seconds()
            if left <= 0:
                raise ValueError("the task's deadline has already passed")
            ttl_s = min(math.ceil(left), self._tokens.max_ttl_s)
        scopes = frozenset(envelope.scopes)
        agent = envelope.principal.kind is PrincipalKind.AGENT
        # an agent's child task is a delegation even to its own kind: the depth always grows
        child_agent = agent and envelope.parent_task_id is not None
        try:
            if envelope.principal == held.principal and not child_agent:
                issued = await self._tokens.narrow(token, scopes, budget_units=units, ttl_s=ttl_s)
            elif agent:
                issued = await self._tokens.delegate(
                    token, envelope.principal, scopes, budget_units=units, ttl_s=ttl_s
                )
            else:
                raise AccessDeniedError(
                    "a task runs as its submitter, or as an agent the submitter delegates to"
                )
        except TokenError as exc:
            raise AccessDeniedError(f"the task's token can't be issued: {exc}") from exc
        return TaskToken(token=SecretStr(issued.token), token_id=issued.claims.token_id)

    async def _record(
        self,
        step: str,
        actor: str,
        task_id: UUID,
        details: dict[str, JsonValue],
        note: str = "",
    ) -> None:
        await self._audit.record(
            AuditEntry(
                entry_id=f"{AUDIT_ACTION}.{step}.{task_id}",
                at=self._clock.now(),
                actor=actor,
                action=f"{AUDIT_ACTION}.{step}",
                subject=str(task_id),
                details=details,
                note=note,
            )
        )
