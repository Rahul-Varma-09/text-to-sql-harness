"""The token service (P6.4): issue, delegate, verify and revoke capability tokens, and the
kill switch.

A token is a signed JWT (``typ`` ``capability``) carrying the whole ``CapabilityToken``, so
any process holding the key verifies it without a lookup. What a signature can't say lives
in the cache store (Redis with MEMORY_CACHE_URL, shared by every process; production
requires it):

- **revocations**, by token id. Revoking a token also revokes every token delegated from it
  (each carries its ancestors' ids in ``lineage``). An entry lives ``GOV_TOKEN_MAX_TTL_S``,
  longer than any token it could stop.
- **the kill switch**: a cutoff time; every token issued at or before it is refused. New
  tokens can be issued afterwards (the agents that should run again ask for them). The
  cutoff lives ``GOV_TOKEN_MAX_TTL_S`` too: after that every token it stops has expired.

Lifetimes are capped at ``GOV_TOKEN_MAX_TTL_S``; a delegated token never outlives, out-scopes
or out-budgets its parent and never goes deeper than ``GOV_DELEGATION_MAX_DEPTH``. Expiry is
checked by the gateway against its clock (``TokenVerifier``). Issuing, revoking and the
kill switch are audited (``governance.token.*``); the token itself never is.
"""

import hashlib
import hmac
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import jwt
from pydantic import JsonValue, PositiveInt, ValidationError

from harness.core import AuditEntry, AuditLog, CacheStore, Clock, CoreModel, Principal
from harness.governance.tokens import (
    CapabilityToken,
    Grant,
    TokenError,
    TokenRevokedError,
    within,
)

TOKEN_TYPE = "capability"  # noqa: S105 - token type claim, not a secret
AUDIT_ACTION = "governance.token"
_DERIVATION = b"t2s capability tokens v1"


def derive_key(auth_key: str) -> str:
    """A key for tool tokens derived from the access-token key, when GOV_TOKEN_SIGNING_KEY
    is unset: different from it, so neither kind of token verifies as the other."""
    return hmac.new(auth_key.encode(), _DERIVATION, hashlib.sha256).hexdigest()


class IssuedToken(CoreModel):
    token: str
    """The bearer string; shown once to whoever asked for it, never stored or logged."""
    claims: CapabilityToken


class KillSwitch(CoreModel):
    engaged: bool
    cutoff: datetime | None = None
    """Tokens issued at or before this are refused."""


def _actor(principal: Principal) -> str:
    return f"{principal.kind.value}:{principal.subject_id}"


class TokenService:
    def __init__(
        self,
        *,
        key: str,
        algorithm: str,
        issuer: str,
        cache: CacheStore,
        audit: AuditLog,
        clock: Clock,
        key_prefix: str,
        default_ttl_s: PositiveInt,
        max_ttl_s: PositiveInt,
        delegation_max_depth: int,
    ) -> None:
        if default_ttl_s > max_ttl_s:
            raise ValueError("the default token lifetime exceeds the maximum")
        self._key = key
        self._algorithm = algorithm
        self._issuer = issuer
        self._cache = cache
        self._audit = audit
        self._clock = clock
        self._prefix = f"{key_prefix}gov:"
        self._default_ttl_s = default_ttl_s
        self._max_ttl_s = max_ttl_s
        self._max_depth = delegation_max_depth

    # ------------------------------------------------------------------ issuing

    async def issue(
        self,
        principal: Principal,
        scopes: frozenset[str],
        *,
        budget_units: PositiveInt,
        by: Principal,
        ttl_s: PositiveInt | None = None,
    ) -> IssuedToken:
        """A token for ``principal`` (a person, or a service acting as itself). ``by`` is who
        asked for it (the principal itself, or an admin). Agents get theirs by delegation."""
        now = self._clock.now()
        claims = self._claims(
            principal,
            scopes,
            budget_units,
            issued_at=now,
            expires_at=now + timedelta(seconds=self._ttl(ttl_s)),
        )
        return await self._sign(claims, by)

    async def delegate(
        self,
        parent: str,
        to: Principal,
        scopes: frozenset[str],
        *,
        budget_units: PositiveInt,
        ttl_s: PositiveInt | None = None,
    ) -> IssuedToken:
        """A token for ``to`` (an agent acting for the parent's holder, or a sub-agent),
        carved out of ``parent``: no more tools, budget, time or depth than it has."""
        held = await self._parent(parent, scopes, budget_units)
        if held.depth + 1 > self._max_depth:
            raise TokenError(f"a token may be delegated at most {self._max_depth} times")
        grant = Grant(
            subject_id=held.principal.subject_id,
            kind=held.principal.kind,
            roles=held.principal.roles,
            scopes=held.scopes,
        )
        return await self._carve(held, to, scopes, budget_units, ttl_s, (*held.chain, grant))

    async def narrow(
        self,
        parent: str,
        scopes: frozenset[str],
        *,
        budget_units: PositiveInt,
        ttl_s: PositiveInt | None = None,
    ) -> IssuedToken:
        """A narrower token for the same holder (one task's share of what they hold): no
        delegation, so the depth doesn't grow, but revoking ``parent`` revokes it too."""
        held = await self._parent(parent, scopes, budget_units)
        return await self._carve(held, held.principal, scopes, budget_units, ttl_s, held.chain)

    async def _parent(
        self, parent: str, scopes: frozenset[str], budget_units: int
    ) -> CapabilityToken:
        held = await self.verify(parent)
        if held.expires_at <= self._clock.now():
            raise TokenError("the parent token has expired")
        if not within(scopes, held.scopes):
            raise TokenError("a derived token can't allow tools its parent doesn't")
        if budget_units > held.budget_units:
            raise TokenError("a derived token can't have more budget than its parent")
        return held

    async def _carve(
        self,
        held: CapabilityToken,
        to: Principal,
        scopes: frozenset[str],
        budget_units: int,
        ttl_s: int | None,
        chain: tuple[Grant, ...],
    ) -> IssuedToken:
        now = self._clock.now()
        claims = self._claims(
            to,
            scopes,
            budget_units,
            issued_at=now,
            expires_at=min(now + timedelta(seconds=self._ttl(ttl_s)), held.expires_at),
            chain=chain,
            lineage=(*held.lineage, held.token_id),
        )
        return await self._sign(claims, held.principal)

    @property
    def max_ttl_s(self) -> int:
        return self._max_ttl_s

    def _ttl(self, ttl_s: int | None) -> int:
        ttl = self._default_ttl_s if ttl_s is None else ttl_s
        if ttl > self._max_ttl_s:
            raise TokenError(f"a token may live at most {self._max_ttl_s} seconds")
        return ttl

    def _claims(
        self,
        principal: Principal,
        scopes: frozenset[str],
        budget_units: int,
        **fields: Any,
    ) -> CapabilityToken:
        try:
            return CapabilityToken(
                token_id=uuid4().hex,
                principal=principal,
                scopes=scopes,
                budget_units=budget_units,
                **fields,
            )
        except ValidationError as exc:
            raise TokenError(f"the token can't be issued: {exc.errors()[0]['msg']}") from exc

    async def _sign(self, claims: CapabilityToken, by: Principal) -> IssuedToken:
        payload: dict[str, Any] = {
            "iss": self._issuer,
            "typ": TOKEN_TYPE,
            "jti": claims.token_id,
            "iat": int(claims.issued_at.timestamp()),
            "exp": int(claims.expires_at.timestamp()),
            "cap": claims.model_dump(mode="json"),
        }
        token = jwt.encode(payload, self._key, algorithm=self._algorithm)
        await self._record(
            "issued",
            by,
            claims.token_id,
            {
                "principal": _actor(claims.principal),
                "scopes": list[JsonValue](sorted(claims.scopes)),
                "budget_units": claims.budget_units,
                "expires_at": claims.expires_at.isoformat(),
                "depth": claims.depth,
                "lineage": list[JsonValue](claims.lineage),
            },
        )
        return IssuedToken(token=token, claims=claims)

    # ------------------------------------------------------------------ verifying

    async def verify(self, token: str) -> CapabilityToken:
        try:
            payload = jwt.decode(
                token,
                self._key,
                algorithms=[self._algorithm],
                issuer=self._issuer,
                # expiry is the gateway's check, against its clock
                options={"verify_exp": False, "require": ["iss", "typ", "jti", "cap"]},
            )
        except jwt.PyJWTError as exc:
            raise TokenError(f"token rejected: {type(exc).__name__}") from exc
        if payload["typ"] != TOKEN_TYPE:
            raise TokenError("not a capability token")
        try:
            claims = CapabilityToken.model_validate(payload["cap"])
        except ValidationError as exc:
            raise TokenError("the token's claims are malformed") from exc
        if claims.token_id != payload["jti"]:
            raise TokenError("the token's id doesn't match its claims")
        await self.check(claims)
        return claims

    async def check(self, claims: CapabilityToken) -> None:
        """Refuse ``claims`` if it, a token it came from, or the kill switch revoked it."""
        for token_id in (*claims.lineage, claims.token_id):
            if await self._cache.get(self._revoked_key(token_id)) is not None:
                raise TokenRevokedError(
                    "the token was revoked"
                    if token_id == claims.token_id
                    else "a token it was delegated from was revoked"
                )
        switch = await self.kill_switch()
        if switch.cutoff is not None and claims.issued_at <= switch.cutoff:
            raise TokenRevokedError("the kill switch stopped every token issued before it")

    # ------------------------------------------------------------------ revoking

    async def revoke(self, token_id: str, *, by: Principal, reason: str = "") -> None:
        """Refuse ``token_id`` and every token delegated from it, from now on, everywhere."""
        await self._cache.set(self._revoked_key(token_id), b"1", self._max_ttl_s)
        await self._record("revoked", by, token_id, {}, note=reason)

    async def engage_kill_switch(self, *, by: Principal, reason: str = "") -> KillSwitch:
        """Refuse every token issued until now. Tokens issued afterwards work."""
        cutoff = self._clock.now()
        await self._cache.set(self._cutoff_key, cutoff.isoformat().encode(), self._max_ttl_s)
        await self._record("kill_switch", by, "all", {"cutoff": cutoff.isoformat()}, note=reason)
        return KillSwitch(engaged=True, cutoff=cutoff)

    async def kill_switch(self) -> KillSwitch:
        """The cutoff in force, if any (it lapses once every token it stopped has expired)."""
        raw = await self._cache.get(self._cutoff_key)
        if raw is None:
            return KillSwitch(engaged=False)
        return KillSwitch(engaged=True, cutoff=datetime.fromisoformat(raw.decode()))

    def _revoked_key(self, token_id: str) -> str:
        return f"{self._prefix}revoked:{token_id}"

    @property
    def _cutoff_key(self) -> str:
        return f"{self._prefix}kill_switch"

    async def _record(
        self,
        what: str,
        by: Principal,
        subject: str,
        details: dict[str, JsonValue],
        note: str = "",
    ) -> None:
        await self._audit.record(
            AuditEntry(
                entry_id=uuid4().hex,
                at=self._clock.now(),
                actor=_actor(by),
                action=f"{AUDIT_ACTION}.{what}",
                subject=subject,
                details=details,
                note=note,
            )
        )
