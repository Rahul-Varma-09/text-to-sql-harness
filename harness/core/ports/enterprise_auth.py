"""EnterpriseAuth port: the enterprise auth service checks a password and names the user's
``resource:role`` pairs; the harness keeps its token server side (harness.auth.sessions).

Contract (docs/runbook/How Authentication Works Today.pdf, "Calls to the enterprise auth
service"): login answers the profile with the token in a header; validate answers 200 (maybe
with a new token) or 401; logout ends the token there."""

from typing import Protocol, runtime_checkable

from pydantic import ConfigDict, Field, JsonValue

from harness.core._base import CoreModel, NonEmptyStr
from harness.core.errors import HarnessError

AUTH_ENTRY_POINT_GROUP = "t2s.auth"
"""Entry-point group of enterprise auth factories: ``memory`` built in, ``enterprise`` from
its adapter."""


class RoleGrant(CoreModel):
    """One resource and the user's roles on it, as the enterprise service sends them."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="ignore")
    resource: NonEmptyStr
    roles: tuple[str, ...] = Field(default=(), alias="userRoles")


class EnterpriseProfile(CoreModel):
    """The fields of the login answer the harness reads; anything else is ignored."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="ignore")
    user_id: NonEmptyStr = Field(alias="userId")
    full_name: str | None = Field(default=None, alias="fullName")
    city: str | None = None
    grants: tuple[RoleGrant, ...] = Field(default=(), alias="userRoles")
    fc_codes: tuple[str, ...] = Field(default=(), alias="fcCodes")
    validity: str | None = None
    properties: dict[str, JsonValue] = Field(default_factory=dict, alias="additionalProperties")

    def pairs(self) -> frozenset[str]:
        """Every ``resource:role`` the user holds, lower case."""
        return frozenset(
            f"{g.resource.strip().lower()}:{r.strip().lower()}"
            for g in self.grants
            for r in g.roles
            if r.strip()
        )


class EnterpriseLogin(CoreModel):
    profile: EnterpriseProfile
    token: NonEmptyStr = Field(repr=False)


class LoginRefusedError(HarnessError):
    """Wrong user id or password, or the account may not log in (400/401/403 there). The
    message is the service's own, safe to show."""


class SessionEndedError(HarnessError):
    """The service no longer accepts the token (validate answered 401)."""


class AuthUnavailableError(HarnessError):
    """The service is unreachable or answered something unexpected."""


@runtime_checkable
class EnterpriseAuth(Protocol):
    async def login(self, user_id: str, password: str) -> EnterpriseLogin:
        """``LoginRefusedError`` or ``AuthUnavailableError``."""
        ...

    async def validate(self, token: str) -> str:
        """The token to keep: a new one if the service issued one, else ``token``.
        ``SessionEndedError`` on 401, ``AuthUnavailableError`` otherwise."""
        ...

    async def logout(self, token: str) -> None:
        """Best effort; ``AuthUnavailableError`` when the service didn't confirm."""
        ...
