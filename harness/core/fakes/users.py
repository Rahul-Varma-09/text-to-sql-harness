"""In-memory UserStore."""

from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime

from harness.core.errors import ConflictError
from harness.core.ports.users import LoginSession, UserRecord
from harness.core.principal import Role


class InMemoryUserStore:
    def __init__(self) -> None:
        self._users: dict[str, UserRecord] = {}
        self._sessions: dict[str, LoginSession] = {}
        self._failures: defaultdict[str, list[datetime]] = defaultdict(list)
        self._mappings: dict[Role, str] = {}

    async def record_user(self, user: UserRecord) -> None:
        self._users[user.user_id] = user

    async def get_user(self, user_id: str) -> UserRecord | None:
        return self._users.get(user_id)

    async def list_users(self) -> Sequence[UserRecord]:
        return tuple(sorted(self._users.values(), key=lambda u: u.last_login_at, reverse=True))

    async def add_session(self, session: LoginSession) -> None:
        if session.id_hash in self._sessions:
            raise ConflictError("session exists")
        self._sessions[session.id_hash] = session

    async def get_session(self, id_hash: str) -> LoginSession | None:
        return self._sessions.get(id_hash)

    async def replace_session(self, session: LoginSession, *, expected_version: int) -> bool:
        stored = self._sessions.get(session.id_hash)
        if stored is None or stored.version != expected_version:
            return False
        self._sessions[session.id_hash] = session
        return True

    async def delete_session(self, id_hash: str) -> None:
        self._sessions.pop(id_hash, None)

    async def delete_sessions_unused_since(self, before: datetime) -> int:
        gone = [k for k, s in self._sessions.items() if s.last_used_at < before]
        for key in gone:
            del self._sessions[key]
        return len(gone)

    async def add_login_failure(self, key: str, at: datetime) -> None:
        self._failures[key].append(at)

    async def count_login_failures(self, key: str, since: datetime) -> int:
        return sum(1 for at in self._failures.get(key, ()) if at >= since)

    async def clear_login_failures(self, key: str) -> None:
        self._failures.pop(key, None)

    async def db_role_mappings(self) -> Mapping[Role, str]:
        return dict(self._mappings)

    async def set_db_role_mapping(self, role: Role, db_role: str | None) -> None:
        if db_role is None:
            self._mappings.pop(role, None)
        else:
            self._mappings[role] = db_role
