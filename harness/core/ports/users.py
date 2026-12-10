"""UserStore port: login sessions, failed-login counts, the people who have logged in, and
the app-role to database-role mapping.

Nobody is created here: the enterprise auth service decides who may log in. A person is
recorded (by pseudonym) the first time they log in, so screens can show names."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Protocol, Self, runtime_checkable

from pydantic import AwareDatetime, Field, JsonValue, NonNegativeInt, model_validator

from harness.core._base import CoreModel, Identifier, NonEmptyStr
from harness.core.principal import Role


class UserRecord(CoreModel):
    """Someone who has logged in, under their pseudonym (``u:<hex>``), as last seen."""

    user_id: NonEmptyStr
    display_name: NonEmptyStr
    roles: frozenset[Role]
    domains: frozenset[Identifier] = frozenset()
    last_login_at: AwareDatetime

    @model_validator(mode="after")
    def _domains_match_role(self) -> Self:
        if (Role.DOMAIN_HEAD in self.roles) != bool(self.domains):
            raise ValueError("the domain_head role and a non-empty domains set go together")
        return self


class LoginSession(CoreModel):
    """One login. Kept under a hash of the session id; the id itself is never stored, and the
    enterprise token never leaves the server."""

    id_hash: NonEmptyStr
    user_id: NonEmptyStr
    """The pseudonym."""
    login_id: NonEmptyStr
    """The enterprise login id, shown back to its owner only."""
    display_name: NonEmptyStr
    profile: dict[str, JsonValue]
    """The enterprise login answer, without the token: city, roles, fc codes, validity..."""
    roles: frozenset[Role]
    domains: frozenset[Identifier] = frozenset()
    granted_by: NonEmptyStr
    """The role pair that let the user in."""
    token: NonEmptyStr = Field(repr=False)
    logged_in_at: AwareDatetime
    last_used_at: AwareDatetime
    refresh_at: AwareDatetime
    """When the token is next validated with the enterprise service."""
    refreshed_at: AwareDatetime | None = None
    refreshing_until: AwareDatetime | None = None
    """Set while one request validates the token, so others don't do it too."""
    db_role: NonEmptyStr | None = None
    """Fixed database role (sessions opened by ``SessionService.issue``); None: from the
    role mapping on each request."""
    version: NonNegativeInt = 0
    """Bumped on every change; ``replace_session`` only succeeds on the version it read."""


@runtime_checkable
class UserStore(Protocol):
    # -------------------------------------------------------------- people

    async def record_user(self, user: UserRecord) -> None:
        """Insert or replace by ``user_id``."""
        ...

    async def get_user(self, user_id: str) -> UserRecord | None: ...

    async def list_users(self) -> Sequence[UserRecord]:
        """Most recent login first."""
        ...

    # -------------------------------------------------------------- sessions

    async def add_session(self, session: LoginSession) -> None: ...

    async def get_session(self, id_hash: str) -> LoginSession | None: ...

    async def replace_session(self, session: LoginSession, *, expected_version: int) -> bool:
        """Store ``session`` if the stored one still has ``expected_version``; False if it
        changed meanwhile or is gone."""
        ...

    async def delete_session(self, id_hash: str) -> None:
        """Idempotent."""
        ...

    async def delete_sessions_unused_since(self, before: datetime) -> int:
        """Drop sessions last used before ``before``; return how many."""
        ...

    # -------------------------------------------------------------- failed logins

    async def add_login_failure(self, key: str, at: datetime) -> None: ...

    async def count_login_failures(self, key: str, since: datetime) -> int: ...

    async def clear_login_failures(self, key: str) -> None: ...

    # -------------------------------------------------------------- database roles

    async def db_role_mappings(self) -> Mapping[Role, str]: ...

    async def set_db_role_mapping(self, role: Role, db_role: str | None) -> None:
        """Map ``role`` to ``db_role``; None removes the mapping."""
        ...
