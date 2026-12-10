"""Login sessions over the enterprise auth service.

The enterprise service checks the password and names the user's ``resource:role`` pairs;
``AUTH_ROLE_MAP`` turns them into harness roles. The token stays here: the browser gets an
HttpOnly cookie holding a random session id, and only a hash of that id is stored. After
``AUTH_SESSION_HOURS`` the next request validates the token again; a session unused for
``AUTH_SESSION_MAX_HOURS`` ends. When the service is down, sessions are kept and the next
request tries again, so an outage doesn't log anyone out."""

import hashlib
import hmac
import logging
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from harness.auth.errors import LockedOutError, NotPermittedError, SessionInvalidError
from harness.config import AuthSettings
from harness.core import (
    AuthUnavailableError,
    Clock,
    EnterpriseAuth,
    EnterpriseProfile,
    LoginRefusedError,
    LoginSession,
    Principal,
    PrincipalKind,
    Role,
    SessionEndedError,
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

TOUCH_EVERY = timedelta(minutes=1)
"""``last_used_at`` is written at most this often per session."""

DomainLister = Callable[[], Awaitable[frozenset[str]]]
"""Every domain in the semantic model: a domain head heads them all."""


def pseudonym(key: str, login_id: str) -> str:
    """``u:`` + the first 24 hex characters of HMAC-SHA256(key, ``enterprise|<login id>``),
    case-insensitive in the login id. Logs, audit and ownership use only this."""
    digest = hmac.new(
        key.encode(), f"enterprise|{login_id.strip().lower()}".encode(), hashlib.sha256
    )
    return f"u:{digest.hexdigest()[:24]}"


def _hash(session_id: str) -> str:
    return hashlib.sha256(session_id.encode()).hexdigest()


@dataclass(frozen=True)
class Grant:
    roles: frozenset[Role]
    granted_by: str
    """The first configured pair the user holds."""


def grant_for(role_map: dict[str, tuple[Role, ...]], pairs: frozenset[str]) -> Grant | None:
    """The harness roles ``pairs`` earn under ``role_map`` (``resource:*`` is any role of the
    resource), or None when they earn none."""
    roles: set[Role] = set()
    first: str | None = None
    resources = {p.partition(":")[0] for p in pairs}
    for configured, mapped in role_map.items():
        wanted = configured.lower()
        resource, _, role = wanted.partition(":")
        if wanted in pairs or (role == "*" and resource in resources):
            roles.update(mapped)
            first = first or configured
    return Grant(frozenset(roles), first) if first else None


class SessionService:
    def __init__(
        self,
        store: UserStore,
        enterprise: EnterpriseAuth,
        auth: AuthSettings,
        clock: Clock,
        *,
        domains: DomainLister,
    ) -> None:
        self._store = store
        self._enterprise = enterprise
        self._auth = auth
        self._clock = clock
        self._domains = domains
        self._period = timedelta(hours=auth.session_hours)
        self._max = timedelta(hours=auth.session_max_hours)
        self._window = timedelta(seconds=auth.lockout_window_s)
        self._claim = timedelta(seconds=auth.request_timeout_s * 2)

    @property
    def max_age_s(self) -> int:
        return int(self._max.total_seconds())

    # -------------------------------------------------------------- login

    async def login(self, user_id: str, password: str, *, client: str) -> tuple[str, LoginSession]:
        """A new session and its id (returned once, never stored).

        ``LockedOutError`` after too many failures for the user id or client address,
        ``LoginRefusedError`` for wrong credentials, ``NotPermittedError`` when the user
        holds none of the configured roles, ``AuthUnavailableError`` when the service is
        down."""
        now = self._clock.now()
        keys = (f"user:{user_id.strip().lower()}", f"client:{client}")
        await self._check_lockout(keys, now)
        try:
            login = await self._enterprise.login(user_id, password)
        except LoginRefusedError:
            for key in keys:
                await self._store.add_login_failure(key, now)
            raise
        await self._store.clear_login_failures(keys[0])
        grant = grant_for(dict(self._auth.role_map), login.profile.pairs())
        if grant is None:
            raise NotPermittedError("your account has none of the roles this app requires")
        session_id = secrets.token_urlsafe(32)
        session = await self._new_session(session_id, login.profile, grant, login.token, now)
        await self._store.add_session(session)
        await self._store.record_user(
            UserRecord(
                user_id=session.user_id,
                display_name=session.display_name,
                roles=session.roles,
                domains=session.domains,
                last_login_at=now,
            )
        )
        log.info("login %s as %s", session.user_id, ", ".join(sorted(session.roles)))
        return session_id, session

    async def _check_lockout(self, keys: tuple[str, str], now: datetime) -> None:
        since = now - self._window
        limits = (self._auth.lockout_per_user, self._auth.lockout_per_client)
        for key, limit in zip(keys, limits, strict=True):
            if await self._store.count_login_failures(key, since) >= limit:
                raise LockedOutError(self._auth.lockout_window_s)

    async def _new_session(
        self, session_id: str, profile: EnterpriseProfile, grant: Grant, token: str, now: datetime
    ) -> LoginSession:
        roles = set(grant.roles)
        domains: frozenset[str] = frozenset()
        if Role.DOMAIN_HEAD in roles:
            domains = await self._domains()
            if not domains:  # nothing to head yet
                roles.discard(Role.DOMAIN_HEAD)
        return LoginSession(
            id_hash=_hash(session_id),
            user_id=pseudonym(self._auth.pseudonym_key.get_secret_value(), profile.user_id),
            login_id=profile.user_id,
            display_name=profile.full_name or profile.user_id,
            profile=profile.model_dump(mode="json", exclude={"grants"})
            | {"roles": [g.model_dump(mode="json", by_alias=True) for g in profile.grants]},
            roles=frozenset(roles),
            domains=domains,
            granted_by=grant.granted_by,
            token=token,
            logged_in_at=now,
            last_used_at=now,
            refresh_at=now + self._period,
        )

    # -------------------------------------------------------------- each request

    async def current(self, session_id: str) -> LoginSession:
        """The live session for ``session_id``, its token validated again when due.
        ``SessionInvalidError`` when there is none, it expired, or the service ended it."""
        id_hash = _hash(session_id)
        session = await self._store.get_session(id_hash)
        now = self._clock.now()
        if session is None:
            raise SessionInvalidError("not logged in or the session ended")
        if session.last_used_at + self._max <= now:
            await self._store.delete_session(id_hash)
            raise SessionInvalidError("not logged in or the session ended")
        if now >= session.refresh_at and (
            session.refreshing_until is None or session.refreshing_until <= now
        ):
            session = await self._refresh(session, now)
        if now - session.last_used_at >= TOUCH_EVERY:
            touched = session.model_copy(
                update={"last_used_at": now, "version": session.version + 1}
            )
            if await self._store.replace_session(touched, expected_version=session.version):
                session = touched
        return session

    async def _refresh(self, session: LoginSession, now: datetime) -> LoginSession:
        """Validate the token; one request at a time per session (the others carry on with
        the session as it is)."""
        claimed = session.model_copy(
            update={"refreshing_until": now + self._claim, "version": session.version + 1}
        )
        if not await self._store.replace_session(claimed, expected_version=session.version):
            return await self._store.get_session(session.id_hash) or session
        try:
            token = await self._enterprise.validate(session.token)
        except SessionEndedError:
            await self._store.delete_session(session.id_hash)
            log.info("session of %s ended by the enterprise service", session.user_id)
            raise SessionInvalidError("not logged in or the session ended") from None
        except AuthUnavailableError as exc:
            log.warning("token refresh for %s deferred: %s", session.user_id, exc)
            kept = claimed.model_copy(
                update={"refreshing_until": None, "version": claimed.version + 1}
            )
            await self._store.replace_session(kept, expected_version=claimed.version)
            return kept
        done = claimed.model_copy(
            update={
                "token": token,
                "refresh_at": now + self._period,
                "refreshed_at": now,
                "refreshing_until": None,
                "version": claimed.version + 1,
            }
        )
        await self._store.replace_session(done, expected_version=claimed.version)
        return done

    async def principal(self, session: LoginSession) -> Principal:
        return Principal(
            subject_id=session.user_id,
            kind=PrincipalKind.USER,
            display_name=session.display_name,
            roles=session.roles,
            domains=session.domains,
            db_role=session.db_role or await self.db_role_for(session.roles),
        )

    # -------------------------------------------------------------- logout

    async def logout(self, session_id: str) -> None:
        """End the token at the enterprise service, then here. A failure there is logged;
        the user is logged out of this app regardless. Idempotent."""
        id_hash = _hash(session_id)
        session = await self._store.get_session(id_hash)
        if session is None:
            return
        try:
            await self._enterprise.logout(session.token)
        except AuthUnavailableError as exc:
            log.warning("enterprise logout for %s failed: %s", session.user_id, exc)
        await self._store.delete_session(id_hash)

    async def purge(self) -> int:
        """Drop sessions unused for the maximum lifetime."""
        return await self._store.delete_sessions_unused_since(self._clock.now() - self._max)

    # -------------------------------------------------------------- local sessions

    async def issue(self, principal: Principal, *, login_id: str | None = None) -> str:
        """A session for ``principal`` without the enterprise service: for tests and the load
        tool, which run against this process's store. Its token is never validated (it is
        due only after the maximum lifetime)."""
        now = self._clock.now()
        session_id = secrets.token_urlsafe(32)
        await self._store.add_session(
            LoginSession(
                id_hash=_hash(session_id),
                user_id=principal.subject_id,
                login_id=login_id or principal.subject_id,
                display_name=principal.display_name,
                profile={},
                roles=principal.roles,
                domains=principal.domains,
                granted_by="local",
                token=secrets.token_urlsafe(16),
                logged_in_at=now,
                last_used_at=now,
                refresh_at=now + self._max,
                db_role=principal.db_role,
            )
        )
        return session_id

    # -------------------------------------------------------------- people, database roles

    async def list_users(self) -> list[UserRecord]:
        return list(await self._store.list_users())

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
