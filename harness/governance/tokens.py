"""Capability tokens: the claims (P6.2); signing, revocation and the kill switch are the
token service's (``token_service.py``, P6.4).

A token says who may call which tools, for how long, within what budget, and through which
chain of delegation: a user grants an agent part of their rights, the agent may grant a
sub-agent part of its own, never more. The gateway re-checks every link on every call.
"""

import secrets
from datetime import datetime
from typing import Protocol, Self, runtime_checkable

from pydantic import AwareDatetime, PositiveInt, model_validator

from harness.core import CoreModel, HarnessError, Principal, PrincipalKind, Role


class Grant(CoreModel):
    """One link of a delegation chain: what the delegator held when they delegated."""

    subject_id: str
    kind: PrincipalKind
    roles: frozenset[Role]
    scopes: frozenset[str]
    """Tool names (``query.ask``) or a module's tools (``semantic.*``)."""


class CapabilityToken(CoreModel):
    token_id: str
    principal: Principal
    """Who calls with this token."""
    scopes: frozenset[str]
    """The tools it may call: names (``query.ask``) or a module's tools (``semantic.*``)."""
    budget_units: PositiveInt
    """What calls may cost in total before the token is spent (P6.2 budgets)."""
    issued_at: AwareDatetime
    expires_at: AwareDatetime
    chain: tuple[Grant, ...] = ()
    """Who delegated, root first (the user, then each agent that passed it on). Empty for a
    token issued to the caller directly."""
    lineage: tuple[str, ...] = ()
    """The ids of the tokens it was delegated from, root first: revoking any of them
    revokes this one too (P6.4)."""

    @model_validator(mode="after")
    def _sane(self) -> Self:
        if self.expires_at <= self.issued_at:
            raise ValueError("a token must expire after it is issued")
        if not self.scopes:
            raise ValueError("a token must allow at least one tool")
        return self

    @property
    def depth(self) -> int:
        return len(self.chain)


def covers(scopes: frozenset[str], tool: str) -> bool:
    """Whether ``scopes`` allow ``tool``: by name, or by its module (``semantic.*``)."""
    module = tool.rsplit(".", 1)[0]
    return tool in scopes or f"{module}.*" in scopes


def within(child: frozenset[str], parent: frozenset[str]) -> bool:
    """Whether every scope of ``child`` is allowed by ``parent`` (delegation never widens)."""
    for scope in child:
        if scope.endswith(".*"):
            if scope not in parent:
                return False  # a whole module needs the whole module
        elif not covers(parent, scope):
            return False
    return True


class TokenError(HarnessError):
    """The token can't be used; ``code`` says why (an audit and gateway reason)."""

    code = "token_invalid"


class TokenRevokedError(TokenError):
    code = "token_revoked"


@runtime_checkable
class TokenVerifier(Protocol):
    async def verify(self, token: str) -> CapabilityToken:
        """The claims of ``token``; ``TokenError`` (or a subclass) when it is unknown,
        forged or revoked. Expiry is the gateway's check, against its clock."""
        ...

    async def check(self, claims: CapabilityToken) -> None:
        """``TokenRevokedError`` when ``claims`` (verified earlier) has since been revoked,
        directly, through a token it was delegated from, or by the kill switch: a held call
        is checked again before it runs."""
        ...


class InMemoryTokens:
    """Opaque random tokens held in this process: a fake for tests. The app uses the token
    service (``TokenService``)."""

    def __init__(self) -> None:
        self._claims: dict[str, CapabilityToken] = {}
        self._revoked: set[str] = set()

    def issue(self, claims: CapabilityToken) -> str:
        token = secrets.token_urlsafe(24)
        self._claims[token] = claims
        return token

    def revoke(self, token_id: str) -> None:
        self._revoked.add(token_id)

    async def verify(self, token: str) -> CapabilityToken:
        claims = self._claims.get(token)
        if claims is None:
            raise TokenError("unknown token")
        await self.check(claims)
        return claims

    async def check(self, claims: CapabilityToken) -> None:
        if {claims.token_id, *claims.lineage} & self._revoked:
            raise TokenRevokedError("the token was revoked")


def remaining_s(claims: CapabilityToken, now: datetime) -> int:
    """Whole seconds until ``claims`` expires, at least 1 (cache entries need a TTL)."""
    return max(1, int((claims.expires_at - now).total_seconds()) + 1)
