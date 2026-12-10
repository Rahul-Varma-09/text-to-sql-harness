"""UserStore on Postgres (tables from migrations 0001_auth and 0010_enterprise_auth)."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any

from psycopg import errors
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from harness.core import ConflictError, LoginSession, Role, UserRecord

USER_COLUMNS = "user_id, display_name, roles, domains, last_login_at"
SESSION_COLUMNS = (
    "id_hash, user_id, login_id, display_name, profile, roles, domains, granted_by, token, "
    "logged_in_at, last_used_at, refresh_at, refreshed_at, refreshing_until, db_role, version"
)
_SESSION_VALUES = ", ".join(f"%({c.strip()})s" for c in SESSION_COLUMNS.split(","))


def _sets(row: Mapping[str, Any]) -> dict[str, Any]:
    return dict(row) | {"roles": frozenset(row["roles"]), "domains": frozenset(row["domains"])}


def _session_params(session: LoginSession) -> dict[str, Any]:
    return session.model_dump() | {
        "roles": sorted(session.roles),
        "domains": sorted(session.domains),
        "profile": Jsonb(session.profile),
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

    # -------------------------------------------------------------- people

    async def record_user(self, user: UserRecord) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                f"INSERT INTO users ({USER_COLUMNS}) VALUES (%(user_id)s, %(display_name)s, "  # noqa: S608
                "%(roles)s, %(domains)s, %(last_login_at)s) ON CONFLICT (user_id) DO UPDATE SET "
                "display_name = EXCLUDED.display_name, roles = EXCLUDED.roles, "
                "domains = EXCLUDED.domains, last_login_at = EXCLUDED.last_login_at",
                user.model_dump() | {"roles": sorted(user.roles), "domains": sorted(user.domains)},
            )

    async def get_user(self, user_id: str) -> UserRecord | None:
        row = await self._one(f"SELECT {USER_COLUMNS} FROM users WHERE user_id = %s", (user_id,))  # noqa: S608
        return UserRecord.model_validate(_sets(row)) if row else None

    async def list_users(self) -> Sequence[UserRecord]:
        async with self._pool.connection() as conn:
            cur = await conn.cursor(row_factory=dict_row).execute(
                f"SELECT {USER_COLUMNS} FROM users ORDER BY last_login_at DESC"  # noqa: S608
            )
            return tuple(UserRecord.model_validate(_sets(r)) for r in await cur.fetchall())

    # -------------------------------------------------------------- sessions

    async def add_session(self, session: LoginSession) -> None:
        try:
            async with self._pool.connection() as conn:
                await conn.execute(
                    f"INSERT INTO auth_sessions ({SESSION_COLUMNS}) VALUES ({_SESSION_VALUES})",  # noqa: S608
                    _session_params(session),
                )
        except errors.UniqueViolation as exc:
            raise ConflictError("session exists") from exc

    async def get_session(self, id_hash: str) -> LoginSession | None:
        row = await self._one(
            f"SELECT {SESSION_COLUMNS} FROM auth_sessions WHERE id_hash = %s",  # noqa: S608
            (id_hash,),
        )
        return LoginSession.model_validate(_sets(row)) if row else None

    async def replace_session(self, session: LoginSession, *, expected_version: int) -> bool:
        columns = [c.strip() for c in SESSION_COLUMNS.split(",") if c.strip() != "id_hash"]
        assignments = ", ".join(f"{c} = %({c})s" for c in columns)
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                f"UPDATE auth_sessions SET {assignments} "  # noqa: S608
                "WHERE id_hash = %(id_hash)s AND version = %(expected)s",
                _session_params(session) | {"expected": expected_version},
            )
            return cur.rowcount == 1

    async def delete_session(self, id_hash: str) -> None:
        async with self._pool.connection() as conn:
            await conn.execute("DELETE FROM auth_sessions WHERE id_hash = %s", (id_hash,))

    async def delete_sessions_unused_since(self, before: datetime) -> int:
        async with self._pool.connection() as conn:
            cur = await conn.execute("DELETE FROM auth_sessions WHERE last_used_at < %s", (before,))
            return cur.rowcount

    # -------------------------------------------------------------- failed logins

    async def add_login_failure(self, key: str, at: datetime) -> None:
        async with self._pool.connection() as conn:
            await conn.execute("INSERT INTO login_failures (key, at) VALUES (%s, %s)", (key, at))
            # keep the table small: no lockout window is longer than a day
            await conn.execute(
                "DELETE FROM login_failures WHERE key = %s AND at < %s - interval '1 day'",
                (key, at),
            )

    async def count_login_failures(self, key: str, since: datetime) -> int:
        row = await self._one(
            "SELECT count(*) AS n FROM login_failures WHERE key = %s AND at >= %s", (key, since)
        )
        return int(row["n"]) if row else 0

    async def clear_login_failures(self, key: str) -> None:
        async with self._pool.connection() as conn:
            await conn.execute("DELETE FROM login_failures WHERE key = %s", (key,))

    # -------------------------------------------------------------- database roles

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
