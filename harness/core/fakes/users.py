"""In-memory UserStore."""

from collections.abc import Mapping, Sequence
from datetime import datetime

from harness.core.errors import ConflictError, NotFoundError
from harness.core.ports.users import RefreshSession, UserRecord
from harness.core.principal import Role


class InMemoryUserStore:
    def __init__(self) -> None:
        self._users: dict[str, UserRecord] = {}
        self._sessions: dict[str, RefreshSession] = {}
        self._mappings: dict[Role, str] = {}

    def _email_taken(self, email: str, except_id: str | None = None) -> bool:
        return any(u.email == email and u.user_id != except_id for u in self._users.values())

    async def add_user(self, user: UserRecord) -> None:
        if user.user_id in self._users or self._email_taken(user.email):
            raise ConflictError(f"user {user.email!r} already exists")
        self._users[user.user_id] = user

    async def get_user(self, user_id: str) -> UserRecord | None:
        return self._users.get(user_id)

    async def find_user_by_email(self, email: str) -> UserRecord | None:
        wanted = email.strip().lower()
        return next((u for u in self._users.values() if u.email == wanted), None)

    async def update_user(self, user: UserRecord) -> None:
        if user.user_id not in self._users:
            raise NotFoundError(f"no user {user.user_id!r}")
        if self._email_taken(user.email, except_id=user.user_id):
            raise ConflictError(f"email {user.email!r} is taken")
        self._users[user.user_id] = user

    async def list_users(self) -> Sequence[UserRecord]:
        return tuple(sorted(self._users.values(), key=lambda u: u.email))

    async def add_session(self, session: RefreshSession) -> None:
        if session.session_id in self._sessions:
            raise ConflictError(f"session {session.session_id!r} exists")
        self._sessions[session.session_id] = session

    async def get_session_by_token_hash(self, token_hash: str) -> RefreshSession | None:
        return next((s for s in self._sessions.values() if s.token_hash == token_hash), None)

    async def update_session(self, session: RefreshSession) -> None:
        if session.session_id not in self._sessions:
            raise NotFoundError(f"no session {session.session_id!r}")
        self._sessions[session.session_id] = session

    async def revoke_session_family(self, family_id: str, at: datetime) -> int:
        revoked = 0
        for key, session in list(self._sessions.items()):
            if session.family_id == family_id and session.revoked_at is None:
                self._sessions[key] = session.model_copy(update={"revoked_at": at})
                revoked += 1
        return revoked

    async def db_role_mappings(self) -> Mapping[Role, str]:
        return dict(self._mappings)

    async def set_db_role_mapping(self, role: Role, db_role: str | None) -> None:
        if db_role is None:
            self._mappings.pop(role, None)
        else:
            self._mappings[role] = db_role
