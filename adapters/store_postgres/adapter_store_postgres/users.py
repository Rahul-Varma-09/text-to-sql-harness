"""UserStore on Postgres (tables from migration 0001_auth)."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from psycopg import errors
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from harness.core import ConflictError, NotFoundError, RefreshSession, Role, UserRecord

USER_COLUMNS = (
    "user_id, email, display_name, password_hash, roles, domains, is_active, "
    "must_change_password, failed_logins, locked_until, last_login_at, created_at, updated_at"
)
SESSION_COLUMNS = (
    "session_id, family_id, user_id, token_hash, issued_at, expires_at, revoked_at, replaced_by"
)


def _user(row: Mapping[str, Any]) -> UserRecord:
    return UserRecord.model_validate(
        dict(row) | {"roles": frozenset(row["roles"]), "domains": frozenset(row["domains"])}
    )


def _user_params(user: UserRecord) -> dict[str, Any]:
    return user.model_dump() | {
        "roles": sorted(user.roles),
        "domains": sorted(user.domains),
    }


class PostgresUserStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def _one(
        self, sql: str, params: Mapping[str, Any] | Sequence[Any]
    ) -> dict[str, Any] | None:
        async with self._pool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute(sql, params)
            return await cur.fetchone()

    async def add_user(self, user: UserRecord) -> None:
        try:
            async with self._pool.connection() as conn:
                await conn.execute(
                    f"INSERT INTO users ({USER_COLUMNS}) VALUES (%(user_id)s, %(email)s, "  # noqa: S608
                    "%(display_name)s, %(password_hash)s, %(roles)s, %(domains)s, %(is_active)s, "
                    "%(must_change_password)s, %(failed_logins)s, %(locked_until)s, "
                    "%(last_login_at)s, %(created_at)s, %(updated_at)s)",
                    _user_params(user),
                )
        except errors.UniqueViolation as exc:
            raise ConflictError(f"user {user.email!r} already exists") from exc

    async def get_user(self, user_id: str) -> UserRecord | None:
        row = await self._one(f"SELECT {USER_COLUMNS} FROM users WHERE user_id = %s", (user_id,))  # noqa: S608
        return _user(row) if row else None

    async def find_user_by_email(self, email: str) -> UserRecord | None:
        row = await self._one(
            f"SELECT {USER_COLUMNS} FROM users WHERE email = %s",  # noqa: S608
            (email.strip().lower(),),
        )
        return _user(row) if row else None

    async def update_user(self, user: UserRecord) -> None:
        try:
            async with self._pool.connection() as conn:
                cur = await conn.execute(
                    "UPDATE users SET email = %(email)s, display_name = %(display_name)s, "
                    "password_hash = %(password_hash)s, roles = %(roles)s, domains = %(domains)s, "
                    "is_active = %(is_active)s, must_change_password = %(must_change_password)s, "
                    "failed_logins = %(failed_logins)s, locked_until = %(locked_until)s, "
                    "last_login_at = %(last_login_at)s, created_at = %(created_at)s, "
                    "updated_at = %(updated_at)s WHERE user_id = %(user_id)s",
                    _user_params(user),
                )
        except errors.UniqueViolation as exc:
            raise ConflictError(f"email {user.email!r} is taken") from exc
        if cur.rowcount == 0:
            raise NotFoundError(f"no user {user.user_id!r}")

    async def list_users(self) -> Sequence[UserRecord]:
        async with self._pool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute(
                f"SELECT {USER_COLUMNS} FROM users ORDER BY email"  # noqa: S608
            )
            return tuple(_user(row) for row in await cur.fetchall())

    async def add_session(self, session: RefreshSession) -> None:
        try:
            async with self._pool.connection() as conn:
                await conn.execute(
                    f"INSERT INTO refresh_sessions ({SESSION_COLUMNS}) VALUES (%(session_id)s, "  # noqa: S608
                    "%(family_id)s, %(user_id)s, %(token_hash)s, %(issued_at)s, %(expires_at)s, "
                    "%(revoked_at)s, %(replaced_by)s)",
                    session.model_dump(),
                )
        except errors.UniqueViolation as exc:
            raise ConflictError(f"session {session.session_id!r} exists") from exc
        except errors.ForeignKeyViolation as exc:
            raise NotFoundError(f"no user {session.user_id!r}") from exc

    async def get_session_by_token_hash(self, token_hash: str) -> RefreshSession | None:
        row = await self._one(
            f"SELECT {SESSION_COLUMNS} FROM refresh_sessions WHERE token_hash = %s",  # noqa: S608
            (token_hash,),
        )
        return RefreshSession.model_validate(row) if row else None

    async def update_session(self, session: RefreshSession) -> None:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE refresh_sessions SET family_id = %(family_id)s, user_id = %(user_id)s, "
                "token_hash = %(token_hash)s, issued_at = %(issued_at)s, "
                "expires_at = %(expires_at)s, revoked_at = %(revoked_at)s, "
                "replaced_by = %(replaced_by)s WHERE session_id = %(session_id)s",
                session.model_dump(),
            )
        if cur.rowcount == 0:
            raise NotFoundError(f"no session {session.session_id!r}")

    async def revoke_session_family(self, family_id: str, at: datetime) -> int:
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "UPDATE refresh_sessions SET revoked_at = %s "
                "WHERE family_id = %s AND revoked_at IS NULL",
                (at, family_id),
            )
            return cur.rowcount

    async def db_role_mappings(self) -> Mapping[Role, str]:
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT app_role, db_role FROM db_role_mappings")
            return {Role(app_role): db_role for app_role, db_role in await cur.fetchall()}

    async def set_db_role_mapping(self, role: Role, db_role: str | None) -> None:
        async with self._pool.connection() as conn:
            if db_role is None:
                await conn.execute(
                    "DELETE FROM db_role_mappings WHERE app_role = %s", (role.value,)
                )
            else:
                await conn.execute(
                    "INSERT INTO db_role_mappings (app_role, db_role) VALUES (%s, %s) "
                    "ON CONFLICT (app_role) DO UPDATE SET db_role = EXCLUDED.db_role",
                    (role.value, db_role),
                )
