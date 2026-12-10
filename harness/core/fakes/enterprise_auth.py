"""In-memory EnterpriseAuth for tests: logins registered in process, nothing else accepted."""

import secrets
from dataclasses import dataclass, field

from harness.core.ports.enterprise_auth import (
    AuthUnavailableError,
    EnterpriseLogin,
    EnterpriseProfile,
    LoginRefusedError,
    RoleGrant,
    SessionEndedError,
)


@dataclass
class _Account:
    password: str
    profile: EnterpriseProfile


@dataclass
class InMemoryEnterpriseAuth:
    """``add`` registers a login; ``down`` makes every call fail as unreachable;
    ``rotate`` makes validate hand out a new token. Tokens it issued stay valid until
    ``end`` or logout."""

    down: bool = False
    rotate: bool = False
    _accounts: dict[str, _Account] = field(default_factory=dict)
    _tokens: dict[str, str] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    def add(
        self,
        user_id: str,
        password: str,
        roles: dict[str, list[str]] | list[str],
        *,
        full_name: str | None = None,
        city: str | None = None,
    ) -> EnterpriseProfile:
        """``roles``: ``{"resource": ["role", ...]}``, or ``["resource:role", ...]``."""
        if isinstance(roles, list):
            grouped: dict[str, list[str]] = {}
            for pair in roles:
                resource, _, role = pair.partition(":")
                grouped.setdefault(resource, []).append(role)
            roles = grouped
        profile = EnterpriseProfile(
            user_id=user_id,
            full_name=full_name,
            city=city,
            grants=tuple(RoleGrant(resource=r, roles=tuple(rs)) for r, rs in roles.items()),
        )
        self._accounts[user_id] = _Account(password, profile)
        return profile

    def end(self, user_id: str) -> None:
        """The service drops every token of ``user_id`` (validate then answers 401)."""
        for token, owner in list(self._tokens.items()):
            if owner == user_id:
                del self._tokens[token]

    def _check(self, call: str) -> None:
        self.calls.append(call)
        if self.down:
            raise AuthUnavailableError("the enterprise auth service is unreachable")

    async def login(self, user_id: str, password: str) -> EnterpriseLogin:
        self._check("login")
        account = self._accounts.get(user_id)
        if account is None or not secrets.compare_digest(account.password, password):
            raise LoginRefusedError("wrong user id or password")
        token = secrets.token_urlsafe(16)
        self._tokens[token] = user_id
        return EnterpriseLogin(profile=account.profile, token=token)

    async def validate(self, token: str) -> str:
        self._check("validate")
        owner = self._tokens.get(token)
        if owner is None:
            raise SessionEndedError("token no longer valid")
        if not self.rotate:
            return token
        del self._tokens[token]
        fresh = secrets.token_urlsafe(16)
        self._tokens[fresh] = owner
        return fresh

    async def logout(self, token: str) -> None:
        self._check("logout")
        self._tokens.pop(token, None)
