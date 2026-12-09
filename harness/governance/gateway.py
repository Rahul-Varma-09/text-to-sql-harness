"""The tool gateway (P6.2): the only way an agent, or anything outside the harness, calls a
tool. Deny by default: a call runs only when every check passes, in this order.

1. **Token**: the verifier knows it, it isn't revoked, it hasn't expired.
2. **Allow-list**: the tool is in the registry, and in the token's scopes.
3. **Delegation**: the chain is no deeper than GOV_DELEGATION_MAX_DEPTH, starts with the
   user an agent acts for, and each link only narrows the one before (scopes and roles).
4. **Arguments**: they match the tool's input contract (before the policy, so it judges
   typed values with defaults filled, never raw input).
5. **Role policy**: the caller's effective roles (theirs, narrowed by every delegator's)
   include one the tool allows, and the policy (P6.3) agrees.
6. **Budget**: the token has the units the tool costs left (charged before the call, so a
   failing call still counts: retries can't run up an unlimited bill).
7. **Approval**: a tool that needs approval isn't run; the call is held for a person (P6.5).
   ``approve`` runs it once a person approves: the token must still be unrevoked (the kill
   switch stops held calls too) and the tool unchanged since the call was held.

The handler then runs as the caller; its output must match the output contract, and
sensitive fields are masked unless the policy clears the caller for them. Every call,
whatever happens, is one audit entry (arguments as a digest, never their values) and one
span.
"""

import hashlib
import itertools
import json
import logging
import time
from collections.abc import Mapping
from enum import StrEnum
from typing import Any, Final, Protocol, runtime_checkable
from uuid import uuid4

from pydantic import AwareDatetime, JsonValue, ValidationError

from harness.core import (
    AuditEntry,
    AuditLog,
    CacheStore,
    Clock,
    CoreModel,
    HarnessError,
    NotFoundError,
    Principal,
    PrincipalKind,
    Role,
    mask_pii,
)
from harness.governance.registry import CapabilityRegistry, ToolContext, ToolSpec, UnknownToolError
from harness.governance.tokens import (
    CapabilityToken,
    TokenError,
    TokenVerifier,
    covers,
    remaining_s,
    within,
)
from harness.observability import Tracer

log = logging.getLogger(__name__)

AUDIT_ACTION: Final = "governance.tool"
BUDGET_KEY: Final = "gov:budget:"
MASKED: Final = "***"


class Decision(StrEnum):
    ALLOWED = "allowed"
    DENIED = "denied"
    HELD = "held"
    """Waiting for a person's approval; nothing ran."""
    FAILED = "failed"
    """Allowed, but the tool failed or broke its output contract."""


class Reason(StrEnum):
    OK = "ok"
    TOKEN_INVALID = "token_invalid"  # noqa: S105 - a reason code, not a secret
    TOKEN_REVOKED = "token_revoked"  # noqa: S105 - a reason code, not a secret
    TOKEN_EXPIRED = "token_expired"  # noqa: S105 - a reason code, not a secret
    UNKNOWN_TOOL = "unknown_tool"
    NOT_IN_SCOPE = "not_in_scope"
    DELEGATION_TOO_DEEP = "delegation_too_deep"
    BAD_DELEGATION = "bad_delegation"
    OVER_SCOPED_DELEGATION = "over_scoped_delegation"
    ROLE_DENIED = "role_denied"
    POLICY_DENIED = "policy_denied"
    INVALID_ARGUMENTS = "invalid_arguments"
    BUDGET_EXHAUSTED = "budget_exhausted"
    APPROVAL_REQUIRED = "approval_required"
    TOOL_FAILED = "tool_failed"
    BAD_OUTPUT = "bad_output"
    TOOL_CHANGED = "tool_changed"


class GatewayResult(CoreModel):
    call_id: str
    tool: str
    decision: Decision
    reason: Reason
    message: str = ""
    """Why, in words, when the call didn't run or failed."""
    output: dict[str, JsonValue] | None = None
    """The tool's output, sensitive fields masked as the policy decided."""
    masked: tuple[str, ...] = ()
    """The output paths that were masked."""
    approval_id: str | None = None
    units: int = 0
    """Charged for this call."""
    remaining_units: int | None = None
    errors: tuple[str, ...] = ()
    """For invalid arguments: what was wrong, field by field."""


# ------------------------------------------------------------------ policy (P6.3 plugs in)


class PolicyDecision(CoreModel):
    allowed: bool
    reason: str = ""
    version: str
    """Which policy decided: recorded in the audit entry."""
    rule: str | None = None
    """The rule that decided; none when the default did."""


@runtime_checkable
class ToolPolicy(Protocol):
    def decide(
        self,
        principal: Principal,
        roles: frozenset[Role],
        spec: ToolSpec,
        arguments: Mapping[str, Any],
    ) -> PolicyDecision:
        """Whether this call may go ahead. Runs after the spec's own role check; it can only
        narrow what the spec allows."""
        ...

    def clears(
        self, principal: Principal, roles: frozenset[Role], spec: ToolSpec, path: str
    ) -> bool:
        """Whether the caller may see the sensitive output field ``path`` unmasked."""
        ...


class SpecPolicy:
    """The policy until the policy file (P6.3): the spec decides; people see sensitive
    fields their roles reach, agents and delegated calls never do (their output goes to a
    model)."""

    version = "spec"

    def decide(
        self,
        principal: Principal,
        roles: frozenset[Role],
        spec: ToolSpec,
        arguments: Mapping[str, Any],
    ) -> PolicyDecision:
        return PolicyDecision(allowed=True, version=self.version)

    def clears(
        self, principal: Principal, roles: frozenset[Role], spec: ToolSpec, path: str
    ) -> bool:
        return principal.kind is PrincipalKind.USER


# ------------------------------------------------------------------ approvals (P6.5 plugs in)


class ApprovalRequest(CoreModel):
    approval_id: str
    call_id: str
    tool: str
    version: str
    """The tool's version when the call was held; a different one at approval won't run."""
    claims: CapabilityToken
    """The token it was called with: re-checked for revocation before it runs."""
    roles: frozenset[Role]
    """The caller's effective roles when held (what masking judges the output by)."""
    arguments: dict[str, JsonValue]
    """Validated against the input contract: what will run if approved."""
    requested_at: AwareDatetime

    @property
    def principal(self) -> Principal:
        return self.claims.principal

    @property
    def token_id(self) -> str:
        return self.claims.token_id


@runtime_checkable
class ApprovalQueue(Protocol):
    async def request(self, request: ApprovalRequest) -> None:
        """Put a held call in front of the people who may approve it."""
        ...

    async def approve(self, approval_id: str, by: Principal, note: str = "") -> ApprovalRequest:
        """Record ``by``'s approval of a pending call and return it to run; an error when it
        isn't pending or ``by`` may not approve it."""
        ...

    async def complete(self, approval_id: str, result: GatewayResult) -> None:
        """Record how the approved call went."""
        ...


class InMemoryApprovals:
    """Held calls in a list: the fake for tests (the app uses ``ApprovalService``)."""

    def __init__(self) -> None:
        self.requests: list[ApprovalRequest] = []
        self.results: dict[str, GatewayResult] = {}

    async def request(self, request: ApprovalRequest) -> None:
        self.requests.append(request)

    async def approve(self, approval_id: str, by: Principal, note: str = "") -> ApprovalRequest:
        for request in self.requests:
            if request.approval_id == approval_id and approval_id not in self.results:
                return request
        raise NotFoundError(f"no pending approval {approval_id!r}")

    async def complete(self, approval_id: str, result: GatewayResult) -> None:
        self.results[approval_id] = result


# ------------------------------------------------------------------ budgets


class BudgetLedger:
    """Units spent per token, in the cache store, so every API process sees the same total
    (Redis with MEMORY_CACHE_URL). An entry lives as long as its token."""

    def __init__(self, cache: CacheStore, clock: Clock) -> None:
        self._cache = cache
        self._clock = clock

    async def spend(self, claims: CapabilityToken, units: int) -> int | None:
        """Charge ``units``; the units left, or None (nothing charged) if they don't fit."""
        key = f"{BUDGET_KEY}{claims.token_id}"
        ttl = remaining_s(claims, self._clock.now())
        total = await self._cache.incr(key, units, ttl)
        if total > claims.budget_units:
            await self._cache.incr(key, -units, ttl)  # give it back: the call won't run
            return None
        return claims.budget_units - total

    async def spent(self, claims: CapabilityToken) -> int:
        value = await self._cache.get(f"{BUDGET_KEY}{claims.token_id}")
        return int(value) if value else 0


# ------------------------------------------------------------------ masking


def mask(output: dict[str, JsonValue], path: str) -> bool:
    """Blank the values at ``path`` (``a.b``, ``a[].b``) in place: strings become ``***``,
    lists become empty. True when anything was masked."""
    head, _, rest = path.partition(".")
    many = head.endswith("[]")
    name = head.removesuffix("[]")
    if name not in output:
        return False
    value = output[name]
    if many:
        if not isinstance(value, list):
            return False
        hit = False
        for item in value:
            if isinstance(item, dict):
                hit = mask(item, rest) or hit
        return hit
    if rest:
        return isinstance(value, dict) and mask(value, rest)
    if value in (None, [], ""):
        return False
    output[name] = [] if isinstance(value, list) else MASKED
    return True


def _digest(arguments: Mapping[str, Any]) -> str:
    canonical = json.dumps(arguments, sort_keys=True, default=str).encode()
    return hashlib.sha256(canonical).hexdigest()


def _actor(principal: Principal) -> str:
    return f"{principal.kind.value}:{principal.subject_id}"


# ------------------------------------------------------------------ the gateway


class AccessRefusedError(HarnessError):
    """A token that can't be used at all (unknown, revoked, expired, a bad delegation): what
    ``ToolGateway.visible`` raises, with the gateway's ``reason``."""

    def __init__(self, reason: Reason, message: str) -> None:
        super().__init__(message)
        self.reason = reason


class _Refused(Exception):  # noqa: N818 - control flow inside call(), never escapes it
    def __init__(self, reason: Reason, message: str, errors: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.reason, self.message, self.errors = reason, message, errors


class ToolGateway:
    def __init__(
        self,
        registry: CapabilityRegistry,
        tokens: TokenVerifier,
        ledger: BudgetLedger,
        approvals: ApprovalQueue,
        audit: AuditLog,
        clock: Clock,
        *,
        delegation_max_depth: int,
        policy: ToolPolicy | None = None,
        tracer: Tracer | None = None,
    ) -> None:
        self._registry = registry
        self._tokens = tokens
        self._ledger = ledger
        self._approvals = approvals
        self._audit = audit
        self._clock = clock
        self._max_depth = delegation_max_depth
        self._policy = policy or SpecPolicy()
        self._tracer = tracer or Tracer("governance")

    @property
    def registry(self) -> CapabilityRegistry:
        return self._registry

    @property
    def policy(self) -> ToolPolicy:
        """The policy deciding calls (a ``FilePolicy`` in the app; shown on the admin page)."""
        return self._policy

    @property
    def policy_version(self) -> str:
        """The policy deciding calls (recorded with every decision)."""
        return str(getattr(self._policy, "version", "unknown"))

    async def call(self, token: str, tool: str, arguments: Mapping[str, Any]) -> GatewayResult:
        call_id = f"call-{uuid4().hex}"
        started = time.monotonic()
        claims: CapabilityToken | None = None
        audit: dict[str, JsonValue] = {"args_digest": _digest(arguments)}
        with self._tracer.stage(
            "call", attributes={"t2s.tool": tool, "t2s.call_id": call_id}
        ) as span:
            try:
                claims = await self._token(token)
                spec = self._allowed(claims, tool)
                roles = self._delegation(claims)
                validated = self._arguments(spec, arguments)
                policy = self._roles(claims, roles, spec, validated.model_dump(mode="json"))
                audit["policy_version"] = policy.version
                if policy.rule:
                    audit["policy_rule"] = (
                        policy.rule
                    )  # also when it refuses: that's when it matters
                if not policy.allowed:
                    raise _Refused(
                        Reason.POLICY_DENIED, policy.reason or "the policy doesn't allow it"
                    )
                remaining = await self._budget(claims, spec)
                if spec.needs_approval:
                    result = await self._hold(call_id, claims, roles, spec, validated, remaining)
                else:
                    result = await self._run(call_id, claims, roles, spec, validated, remaining)
            except _Refused as refused:
                result = GatewayResult(
                    call_id=call_id,
                    tool=tool,
                    decision=Decision.DENIED,
                    reason=refused.reason,
                    message=refused.message,
                    errors=refused.errors,
                )
            span.set_attribute("t2s.decision", result.decision.value)
            span.set_attribute("t2s.reason", result.reason.value)
            if claims is not None:
                span.set_attribute("t2s.principal", _actor(claims.principal))
        audit["duration_ms"] = int((time.monotonic() - started) * 1000)
        await self._record(result, claims, audit)
        return result

    async def visible(self, token: str) -> list[ToolSpec]:
        """The tools ``token`` may call: registered, in its scopes, and allowed to its
        effective roles, the same checks ``call`` makes before the arguments (the policy may
        still refuse a call on its arguments). ``AccessRefusedError`` when the token itself
        can't be used. Not audited: listing runs nothing."""
        try:
            claims = await self._token(token)
            roles = self._delegation(claims)
        except _Refused as refused:
            raise AccessRefusedError(refused.reason, refused.message) from None
        return [
            s for s in self._registry.specs() if covers(claims.scopes, s.name) and roles & s.roles
        ]

    # ---- the checks, in order; each raises _Refused

    async def _token(self, token: str) -> CapabilityToken:
        try:
            claims = await self._tokens.verify(token)
        except TokenError as exc:
            raise _Refused(Reason(exc.code), "the token can't be used") from exc
        if claims.expires_at <= self._clock.now():
            raise _Refused(Reason.TOKEN_EXPIRED, "the token has expired")
        return claims

    def _allowed(self, claims: CapabilityToken, tool: str) -> ToolSpec:
        try:
            spec = self._registry.get(tool).spec
        except UnknownToolError as exc:
            raise _Refused(Reason.UNKNOWN_TOOL, f"there is no tool named {tool!r}") from exc
        if not covers(claims.scopes, tool):
            raise _Refused(Reason.NOT_IN_SCOPE, f"this token doesn't allow {tool!r}")
        return spec

    def _delegation(self, claims: CapabilityToken) -> frozenset[Role]:
        """The caller's effective roles: theirs, narrowed by every delegator's."""
        principal, chain = claims.principal, claims.chain
        if claims.depth > self._max_depth:
            raise _Refused(
                Reason.DELEGATION_TOO_DEEP,
                f"delegated {claims.depth} times; at most {self._max_depth} allowed",
            )
        if principal.kind is PrincipalKind.AGENT and (
            not chain or chain[0].subject_id != principal.on_behalf_of
        ):
            raise _Refused(
                Reason.BAD_DELEGATION, "an agent's token must be delegated by the user it acts for"
            )
        roles = principal.roles
        scopes = [g.scopes for g in chain] + [claims.scopes]
        for parent, child in itertools.pairwise(scopes):
            if not within(child, parent):
                raise _Refused(
                    Reason.OVER_SCOPED_DELEGATION,
                    "a delegated token allows tools its delegator didn't have",
                )
        for grant in chain:
            roles = roles & grant.roles
        return frozenset(roles)

    def _roles(
        self,
        claims: CapabilityToken,
        roles: frozenset[Role],
        spec: ToolSpec,
        arguments: Mapping[str, Any],
    ) -> PolicyDecision:
        """The policy's decision for a role the spec allows (the caller acts on a refusal)."""
        if not roles & spec.roles:
            raise _Refused(Reason.ROLE_DENIED, f"your role doesn't allow {spec.name!r}")
        return self._policy.decide(claims.principal, roles, spec, arguments)

    def _arguments(self, spec: ToolSpec, arguments: Mapping[str, Any]) -> Any:
        try:
            return spec.input_model.model_validate(arguments)
        except ValidationError as exc:
            errors = tuple(
                f"{'.'.join(str(p) for p in e['loc']) or '(input)'}: {e['msg']}"
                for e in exc.errors()
            )
            raise _Refused(
                Reason.INVALID_ARGUMENTS, f"the arguments don't match {spec.name!r}", errors
            ) from exc

    async def _budget(self, claims: CapabilityToken, spec: ToolSpec) -> int:
        remaining = await self._ledger.spend(claims, spec.budget_units)
        if remaining is None:
            raise _Refused(
                Reason.BUDGET_EXHAUSTED,
                f"{spec.name!r} costs {spec.budget_units} units; the token's budget is spent",
            )
        return remaining

    # ---- what happens to an allowed call

    async def _hold(
        self,
        call_id: str,
        claims: CapabilityToken,
        roles: frozenset[Role],
        spec: ToolSpec,
        validated: Any,
        remaining: int,
    ) -> GatewayResult:
        approval_id = f"approval-{uuid4().hex}"
        await self._approvals.request(
            ApprovalRequest(
                approval_id=approval_id,
                call_id=call_id,
                tool=spec.name,
                version=spec.version,
                claims=claims,
                roles=roles,
                arguments=validated.model_dump(mode="json"),
                requested_at=self._clock.now(),
            )
        )
        return GatewayResult(
            call_id=call_id,
            tool=spec.name,
            decision=Decision.HELD,
            reason=Reason.APPROVAL_REQUIRED,
            message="held for approval: it runs once a person approves it",
            approval_id=approval_id,
            units=spec.budget_units,
            remaining_units=remaining,
        )

    async def approve(self, approval_id: str, approver: Principal, note: str = "") -> GatewayResult:
        """Approve a held call as ``approver`` and run it as its caller. The approval queue
        decides whether ``approver`` may (errors pass through: nothing ran, nothing is
        recorded here); then the token must not be revoked and the tool must be the version
        that was held. Either way the outcome goes back to the queue and the audit trail."""
        request = await self._approvals.approve(approval_id, approver, note)
        call_id = f"call-{uuid4().hex}"
        claims = request.claims
        remaining = claims.budget_units - await self._ledger.spent(claims)
        audit: dict[str, JsonValue] = {
            "args_digest": _digest(request.arguments),
            "held_call_id": request.call_id,
            "approved_by": _actor(approver),
        }
        with self._tracer.stage(
            "call",
            attributes={"t2s.tool": request.tool, "t2s.call_id": call_id, "t2s.approval": True},
        ) as span:
            result = await self._run_approved(call_id, request, remaining)
            span.set_attribute("t2s.decision", result.decision.value)
            span.set_attribute("t2s.reason", result.reason.value)
            span.set_attribute("t2s.principal", _actor(claims.principal))
        await self._approvals.complete(approval_id, result)
        await self._record(result, claims, audit)
        return result

    async def _run_approved(
        self, call_id: str, request: ApprovalRequest, remaining: int
    ) -> GatewayResult:
        def refused(reason: Reason, message: str) -> GatewayResult:
            return GatewayResult(
                call_id=call_id,
                tool=request.tool,
                decision=Decision.DENIED,
                reason=reason,
                message=message,
                approval_id=request.approval_id,
            )

        try:
            await self._tokens.check(request.claims)
        except TokenError as exc:
            return refused(Reason(exc.code), f"the token can't be used any more: {exc}")
        if request.tool not in self._registry or (
            self._registry.get(request.tool).spec.version != request.version
        ):
            return refused(Reason.TOOL_CHANGED, f"{request.tool!r} changed since the call was held")
        spec = self._registry.get(request.tool).spec
        validated = spec.input_model.model_validate(request.arguments)
        result = await self._run(call_id, request.claims, request.roles, spec, validated, remaining)
        return result.model_copy(update={"approval_id": request.approval_id})

    async def _run(
        self,
        call_id: str,
        claims: CapabilityToken,
        roles: frozenset[Role],
        spec: ToolSpec,
        validated: Any,
        remaining: int,
    ) -> GatewayResult:
        def result(
            decision: Decision, reason: Reason, message: str = "", **more: Any
        ) -> GatewayResult:
            return GatewayResult(
                call_id=call_id,
                tool=spec.name,
                units=spec.budget_units,
                remaining_units=remaining,
                decision=decision,
                reason=reason,
                message=message,
                **more,
            )

        handler = self._registry.get(spec.name).handler
        try:
            output = await handler(
                validated, ToolContext(principal=claims.principal, call_id=call_id)
            )
        except HarnessError as exc:  # the harness's own errors are safe to show
            return result(Decision.FAILED, Reason.TOOL_FAILED, str(exc))
        except Exception:
            log.exception("tool %s failed (call %s)", spec.name, call_id)
            return result(
                Decision.FAILED,
                Reason.TOOL_FAILED,
                f"{spec.name!r} failed; the details are in the log",
            )
        if not isinstance(output, spec.output_model):
            log.error("tool %s returned %s, not its contract", spec.name, type(output).__name__)
            return result(
                Decision.FAILED,
                Reason.BAD_OUTPUT,
                f"{spec.name!r} returned something other than its contract",
            )
        data: dict[str, JsonValue] = output.model_dump(mode="json")
        masked = tuple(
            path
            for path in spec.sensitive_fields
            if not self._policy.clears(claims.principal, roles, spec, path) and mask(data, path)
        )
        return result(Decision.ALLOWED, Reason.OK, output=data, masked=masked)

    async def _record(
        self, result: GatewayResult, claims: CapabilityToken | None, extra: dict[str, JsonValue]
    ) -> None:
        details: dict[str, JsonValue] = {
            **extra,
            "decision": result.decision.value,
            "reason": result.reason.value,
            "units": result.units,
            "registry": self._registry.fingerprint(),
        }
        if result.tool in self._registry:
            details["version"] = self._registry.get(result.tool).spec.version
        if claims is not None:
            details["token_id"] = claims.token_id
            details["chain"] = [f"{g.kind.value}:{g.subject_id}" for g in claims.chain]
            if claims.principal.on_behalf_of:
                details["on_behalf_of"] = claims.principal.on_behalf_of
        if result.approval_id:
            details["approval_id"] = result.approval_id
        if result.masked:
            details["masked"] = list(result.masked)
        await self._audit.record(
            AuditEntry(
                entry_id=result.call_id,
                at=self._clock.now(),
                actor=_actor(claims.principal) if claims else "unknown:token",
                action=f"{AUDIT_ACTION}.{result.decision.value}",
                subject=result.tool,
                details=details,
                note=mask_pii(result.message),  # errors may echo arguments (P10.6)
            )
        )
