"""UserStore port: users, role assignments, refresh sessions and the app-role to
database-role mapping. In-memory fake now; the Postgres store lands with P1.1's metadata
store and migrations."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Protocol, Self, runtime_checkable

from pydantic import AwareDatetime, Field, NonNegativeInt, field_validator, model_validator

from harness.core._base import CoreModel, Identifier, NonEmptyStr
from harness.core.principal import Role


class UserRecord(CoreModel):
    user_id: NonEmptyStr
    email: NonEmptyStr
    """Stored lower-case; unique."""
    display_name: NonEmptyStr
    password_hash: NonEmptyStr = Field(repr=False)
    roles: frozenset[Role]
    domains: frozenset[Identifier] = frozenset()
    is_active: bool = True
    must_change_password: bool = False
    failed_logins: NonNegativeInt = 0
    locked_until: AwareDatetime | None = None
    last_login_at: AwareDatetime | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @field_validator("email")
    @classmethod
    def _normalise_email(cls, value: str) -> str:
        value = value.strip().lower()
        local, at, domain = value.partition("@")
        if not (local and at and "." in domain):
            raise ValueError("not an email address")
        return value

    @model_validator(mode="after")
    def _domains_match_role(self) -> Self:
        if (Role.DOMAIN_HEAD in self.roles) != bool(self.domains):
            raise ValueError("the domain_head role and a non-empty domains set go together")
        return self


class RefreshSession(CoreModel):
    """One refresh token. Rotation creates a new session in the same family; presenting a
    rotated (revoked) token revokes the whole family."""

    session_id: NonEmptyStr
    family_id: NonEmptyStr
    user_id: NonEmptyStr
    token_hash: NonEmptyStr = Field(repr=False)
    """SHA-256 of the token; the token itself is never stored."""
    issued_at: AwareDatetime
    expires_at: AwareDatetime
    revoked_at: AwareDatetime | None = None
    replaced_by: NonEmptyStr | None = None


@runtime_checkable
class UserStore(Protocol):
    async def add_user(self, user: UserRecord) -> None:
        """Raise ``ConflictError`` if the user id or email is taken."""
        ...

    async def get_user(self, user_id: str) -> UserRecord | None: ...

    async def find_user_by_email(self, email: str) -> UserRecord | None:
        """Case-insensitive."""
        ...

    async def update_user(self, user: UserRecord) -> None:
        """Replace by ``user_id``; ``NotFoundError`` if absent, ``ConflictError`` on a taken
        email."""
        ...

    async def list_users(self) -> Sequence[UserRecord]:
        """Ordered by email."""
        ...

    async def add_session(self, session: RefreshSession) -> None: ...

    async def get_session_by_token_hash(self, token_hash: str) -> RefreshSession | None: ...

    async def update_session(self, session: RefreshSession) -> None:
        """Replace by ``session_id``; ``NotFoundError`` if absent."""
        ...

    async def revoke_session_family(self, family_id: str, at: datetime) -> int:
        """Revoke every unrevoked session in the family; return how many."""
        ...

    async def db_role_mappings(self) -> Mapping[Role, str]: ...

    async def set_db_role_mapping(self, role: Role, db_role: str | None) -> None:
        """Map ``role`` to ``db_role``; None removes the mapping."""
        ...
