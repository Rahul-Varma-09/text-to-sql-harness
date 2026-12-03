"""AuthService: users, login with lockout and rate limiting, refresh-token rotation, logout,
and the Principal (with its database role) every request runs as."""

import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import uuid4

from harness.auth.errors import InvalidCredentialsError, InvalidRefreshTokenError
from harness.auth.passwords import Passwords
from harness.auth.ratelimit import RateLimiter
from harness.auth.tokens import AccessTokens
from harness.config import AppSettings, AuthSettings
from harness.core import (
    Clock,
    NotFoundError,
    Principal,
    PrincipalKind,
    RefreshSession,
    Role,
    UserRecord,
    UserStore,
)

log = logging.getLogger(__name__)

ROLE_PRECEDENCE: tuple[Role, ...] = (
    Role.ADMIN,
    Role.APPROVER,
    Role.DOMAIN_HEAD,
    Role.DATA_STEWARD,
    Role.DATA_ENGINEER,
    Role.ANALYST,
    Role.VIEWER,
)
"""When a user's roles map to different database roles, the first role here wins."""


@dataclass(frozen=True)
class TokenPair:
    access_token: str
    access_expires_in_s: int
    refresh_token: str
    refresh_expires_at: datetime


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthService:
    def __init__(
        self,
        store: UserStore,
        auth: AuthSettings,
        app: AppSettings,
        clock: Clock,
        *,
        passwords: Passwords | None = None,
    ) -> None:
        self._store = store
        self._auth = auth
        self._clock = clock
        self.passwords = passwords or Passwords(auth)
        self.tokens = AccessTokens(auth, app, clock)
        self._limiter = RateLimiter(auth.login_rate_per_min, clock)

    # ------------------------------------------------------------------ users

    async def create_user(
        self,
        *,
        email: str,
        display_name: str,
        password: str,
        roles: frozenset[Role],
        domains: frozenset[str] = frozenset(),
        must_change_password: bool = False,
    ) -> UserRecord:
        self.passwords.check_policy(password)
        now = self._clock.now()
        user = UserRecord(
            user_id=f"u-{uuid4().hex}",
            email=email,
            display_name=display_name,
            password_hash=self.passwords.hash(password),
            roles=roles,
            domains=domains,
            must_change_password=must_change_password,
            created_at=now,
            updated_at=now,
        )
        await self._store.add_user(user)
        return user

    async def update_user(self, user_id: str, **changes: object) -> UserRecord:
        """Admin edits: display_name, roles, domains, is_active. Never the password hash."""
        allowed = {"display_name", "roles", "domains", "is_active"}
        if unknown := set(changes) - allowed:
            raise ValueError(f"cannot change {', '.join(sorted(unknown))}")
        user = await self._require_user(user_id)
        updated = UserRecord.model_validate(
            user.model_dump() | changes | {"updated_at": self._clock.now()}
        )
        await self._store.update_user(updated)
        return updated

    async def unlock(self, user_id: str) -> UserRecord:
        user = await self._require_user(user_id)
        return await self._save(user, failed_logins=0, locked_until=None)

    async def change_password(self, user_id: str, current: str, new: str) -> UserRecord:
        user = await self._require_user(user_id)
        if not self.passwords.verify(user.password_hash, current):
            raise InvalidCredentialsError("current password is wrong")
        self.passwords.check_policy(new)
        return await self._save(
            user, password_hash=self.passwords.hash(new), must_change_password=False
        )

    async def reset_password(self, user_id: str, new: str) -> UserRecord:
        """Admin reset: the user must change it at next login."""
        self.passwords.check_policy(new)
        user = await self._require_user(user_id)
        return await self._save(
            user,
            password_hash=self.passwords.hash(new),
            must_change_password=True,
            failed_logins=0,
            locked_until=None,
        )

    async def list_users(self) -> list[UserRecord]:
        return list(await self._store.list_users())

    async def get_user(self, user_id: str) -> UserRecord:
        return await self._require_user(user_id)

    # ------------------------------------------------------------------ login

    async def login(self, email: str, password: str, *, client: str) -> TokenPair:
        """Generic InvalidCredentialsError for every failure; RateLimitedError per client."""
        self._limiter.hit(client)
        now = self._clock.now()
        user = await self._store.find_user_by_email(email)
        if user is None:
            self.passwords.burn(password)
            raise InvalidCredentialsError("unknown email")
        if user.locked_until is not None and user.locked_until > now:
            self.passwords.burn(password)
            raise InvalidCredentialsError("account locked")
        if not self.passwords.verify(user.password_hash, password):
            await self._record_failure(user, now)
            raise InvalidCredentialsError("wrong password")
        if not user.is_active:
            raise InvalidCredentialsError("account inactive")
        changes: dict[str, object] = {
            "failed_logins": 0,
            "locked_until": None,
            "last_login_at": now,
        }
        if self.passwords.needs_rehash(user.password_hash):
            changes["password_hash"] = self.passwords.hash(password)
        user = await self._save(user, **changes)
        return await self._issue(user, family_id=uuid4().hex)

    async def _record_failure(self, user: UserRecord, now: datetime) -> None:
        failed = user.failed_logins + 1
        if failed >= self._auth.max_failed_logins:
            log.warning("locking %s after %d failed logins", user.user_id, failed)
            locked_until = now + timedelta(seconds=self._auth.lockout_s)
            await self._save(user, failed_logins=0, locked_until=locked_until)
        else:
            await self._save(user, failed_logins=failed)

    # ------------------------------------------------------------------ refresh, logout

    async def refresh(self, refresh_token: str) -> TokenPair:
        """Rotate: the presented token is spent and a new pair issued in the same family.
        Presenting a spent token again means it leaked, so the whole family is revoked."""
        now = self._clock.now()
        session = await self._store.get_session_by_token_hash(_token_hash(refresh_token))
        if session is None:
            raise InvalidRefreshTokenError("unknown refresh token")
        if session.revoked_at is not None:
            revoked = await self._store.revoke_session_family(session.family_id, now)
            log.warning("refresh token reuse for %s; revoked %d", session.user_id, revoked)
            raise InvalidRefreshTokenError("refresh token reused")
        if session.expires_at <= now:
            raise InvalidRefreshTokenError("refresh token expired")
        user = await self._store.get_user(session.user_id)
        if user is None or not user.is_active:
            await self._store.revoke_session_family(session.family_id, now)
            raise InvalidRefreshTokenError("user missing or inactive")
        pair, new_session_id = await self._issue_with_id(user, family_id=session.family_id)
        await self._store.update_session(
            session.model_copy(update={"revoked_at": now, "replaced_by": new_session_id})
        )
        return pair

    async def logout(self, refresh_token: str) -> None:
        """Revoke the token's family. Idempotent; unknown tokens are ignored."""
        session = await self._store.get_session_by_token_hash(_token_hash(refresh_token))
        if session is not None:
            await self._store.revoke_session_family(session.family_id, self._clock.now())

    # ------------------------------------------------------------------ principal, roles

    async def principal_for(self, user: UserRecord) -> Principal:
        return Principal(
            subject_id=user.user_id,
            kind=PrincipalKind.USER,
            display_name=user.display_name,
            roles=user.roles,
            domains=user.domains,
            db_role=await self.db_role_for(user.roles),
        )

    async def db_role_for(self, roles: frozenset[Role]) -> str:
        mappings = await self._store.db_role_mappings()
        for role in ROLE_PRECEDENCE:
            if role in roles and role in mappings:
                return mappings[role]
        return self._auth.default_db_role

    async def db_role_mappings(self) -> dict[Role, str]:
        return dict(await self._store.db_role_mappings())

    async def set_db_role_mapping(self, role: Role, db_role: str | None) -> None:
        await self._store.set_db_role_mapping(role, db_role)

    # ------------------------------------------------------------------ bootstrap

    async def ensure_bootstrap_admin(self) -> UserRecord | None:
        """Create the configured first admin if no active admin exists. Returns it if created."""
        email, password = self._auth.bootstrap_admin_email, self._auth.bootstrap_admin_password
        if email is None or password is None:
            return None
        users = await self._store.list_users()
        if any(Role.ADMIN in u.roles and u.is_active for u in users):
            return None
        existing = await self._store.find_user_by_email(email)
        if existing is not None:
            log.warning("granting admin to existing bootstrap user %s", existing.user_id)
            return await self._save(existing, roles=existing.roles | {Role.ADMIN}, is_active=True)
        log.warning(
            "creating bootstrap admin %s; the password must be changed at first login", email
        )
        return await self.create_user(
            email=email,
            display_name="Administrator",
            password=password.get_secret_value(),
            roles=frozenset({Role.ADMIN}),
            must_change_password=True,
        )

    # ------------------------------------------------------------------ internals

    async def _require_user(self, user_id: str) -> UserRecord:
        user = await self._store.get_user(user_id)
        if user is None:
            raise NotFoundError(f"no user {user_id!r}")
        return user

    async def _save(self, user: UserRecord, **changes: object) -> UserRecord:
        updated = user.model_copy(update=changes | {"updated_at": self._clock.now()})
        await self._store.update_user(updated)
        return updated

    async def _issue(self, user: UserRecord, *, family_id: str) -> TokenPair:
        pair, _ = await self._issue_with_id(user, family_id=family_id)
        return pair

    async def _issue_with_id(self, user: UserRecord, *, family_id: str) -> tuple[TokenPair, str]:
        now = self._clock.now()
        refresh_token = secrets.token_urlsafe(32)
        session = RefreshSession(
            session_id=uuid4().hex,
            family_id=family_id,
            user_id=user.user_id,
            token_hash=_token_hash(refresh_token),
            issued_at=now,
            expires_at=now + timedelta(seconds=self._auth.refresh_ttl_s),
        )
        await self._store.add_session(session)
        pair = TokenPair(
            access_token=self.tokens.issue(await self.principal_for(user)),
            access_expires_in_s=self._auth.access_ttl_s,
            refresh_token=refresh_token,
            refresh_expires_at=session.expires_at,
        )
        return pair, session.session_id
