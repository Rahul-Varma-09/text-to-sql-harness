"""AuthService: login, lockout, rate limit, refresh rotation, logout, role mapping, bootstrap."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr

from harness.auth import (
    AuthService,
    InvalidCredentialsError,
    InvalidRefreshTokenError,
    InvalidTokenError,
    PasswordPolicyError,
    RateLimitedError,
)
from harness.config import Settings
from harness.core import ConflictError, FakeClock, InMemoryUserStore, Role, UserRecord

NOW = datetime(2026, 11, 30, 9, 0, 5, tzinfo=UTC)
PASSWORD = "correct horse battery"


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock(NOW)


@pytest.fixture
def store() -> InMemoryUserStore:
    return InMemoryUserStore()


@pytest.fixture
def auth(settings: Settings, store: InMemoryUserStore, clock: FakeClock) -> AuthService:
    return AuthService(store, settings.auth, settings.app, clock)


@pytest.fixture
async def asha(auth: AuthService) -> UserRecord:
    return await auth.create_user(
        email="Asha@Example.in",
        display_name="Asha",
        password=PASSWORD,
        roles=frozenset({Role.VIEWER}),
    )


# ------------------------------------------------------------------ users


async def test_create_user_normalises_email_and_hashes(asha: UserRecord) -> None:
    assert asha.email == "asha@example.in"
    assert asha.password_hash.startswith("$argon2id$")
    assert PASSWORD not in repr(asha)


async def test_duplicate_email_is_refused(auth: AuthService, asha: UserRecord) -> None:
    with pytest.raises(ConflictError):
        await auth.create_user(
            email="ASHA@example.in",
            display_name="X",
            password=PASSWORD,
            roles=frozenset({Role.VIEWER}),
        )


async def test_short_password_is_refused(auth: AuthService) -> None:
    with pytest.raises(PasswordPolicyError):
        await auth.create_user(
            email="x@example.in", display_name="X", password="short", roles=frozenset({Role.VIEWER})
        )


# ------------------------------------------------------------------ login


async def test_login_issues_tokens_for_the_principal(auth: AuthService, asha: UserRecord) -> None:
    pair = await auth.login("ASHA@example.in", PASSWORD, client="c1")
    principal = auth.tokens.verify(pair.access_token)
    assert principal.subject_id == asha.user_id
    assert principal.roles == {Role.VIEWER}
    assert principal.db_role == "harness_ro"  # AUTH_DEFAULT_DB_ROLE
    assert pair.refresh_token
    assert pair.refresh_expires_at == NOW + timedelta(days=7)


@pytest.mark.parametrize(
    ("email", "password"),
    [("asha@example.in", "wrong password!!"), ("nobody@example.in", PASSWORD)],
)
async def test_bad_credentials_look_the_same(
    auth: AuthService, asha: UserRecord, email: str, password: str
) -> None:
    with pytest.raises(InvalidCredentialsError):
        await auth.login(email, password, client="c1")


async def test_lockout_after_max_failures_then_expiry(
    auth: AuthService,
    asha: UserRecord,
    clock: FakeClock,
    settings: Settings,
    store: InMemoryUserStore,
) -> None:
    for _ in range(settings.auth.max_failed_logins):
        with pytest.raises(InvalidCredentialsError):
            await auth.login(asha.email, "wrong password!!", client=f"c{_}")
    locked = await store.get_user(asha.user_id)
    assert locked is not None
    assert locked.locked_until == NOW + timedelta(seconds=settings.auth.lockout_s)
    with pytest.raises(InvalidCredentialsError, match="locked"):
        await auth.login(asha.email, PASSWORD, client="c9")  # right password, still locked
    clock.advance(timedelta(seconds=settings.auth.lockout_s))
    await auth.login(asha.email, PASSWORD, client="c9")


async def test_success_resets_the_failure_count(
    auth: AuthService, asha: UserRecord, store: InMemoryUserStore
) -> None:
    with pytest.raises(InvalidCredentialsError):
        await auth.login(asha.email, "wrong password!!", client="c1")
    await auth.login(asha.email, PASSWORD, client="c1")
    user = await store.get_user(asha.user_id)
    assert user is not None
    assert (user.failed_logins, user.last_login_at) == (0, NOW)


async def test_admin_unlock(auth: AuthService, asha: UserRecord, settings: Settings) -> None:
    for i in range(settings.auth.max_failed_logins):
        with pytest.raises(InvalidCredentialsError):
            await auth.login(asha.email, "wrong password!!", client=f"c{i}")
    await auth.unlock(asha.user_id)
    await auth.login(asha.email, PASSWORD, client="c9")


async def test_inactive_user_cannot_log_in(auth: AuthService, asha: UserRecord) -> None:
    await auth.update_user(asha.user_id, is_active=False)
    with pytest.raises(InvalidCredentialsError, match="inactive"):
        await auth.login(asha.email, PASSWORD, client="c1")


async def test_rate_limit_per_client_per_minute(
    auth: AuthService, asha: UserRecord, clock: FakeClock, settings: Settings
) -> None:
    for _ in range(settings.auth.login_rate_per_min):
        await auth.login(asha.email, PASSWORD, client="10.0.0.1")
    with pytest.raises(RateLimitedError) as info:
        await auth.login(asha.email, PASSWORD, client="10.0.0.1")
    assert info.value.retry_after_s == 55  # NOW is 5 s into the minute
    await auth.login(asha.email, PASSWORD, client="10.0.0.2")  # other clients unaffected
    clock.advance(timedelta(seconds=55))
    await auth.login(asha.email, PASSWORD, client="10.0.0.1")


async def test_login_rehashes_weak_hashes(
    settings: Settings, store: InMemoryUserStore, clock: FakeClock, asha: UserRecord
) -> None:
    stronger = AuthService(
        store, settings.auth.model_copy(update={"argon2_time_cost": 2}), settings.app, clock
    )
    await stronger.login(asha.email, PASSWORD, client="c1")
    user = await store.get_user(asha.user_id)
    assert user is not None
    assert "t=2" in user.password_hash


# ------------------------------------------------------------------ refresh and logout


async def test_refresh_rotates(auth: AuthService, asha: UserRecord, clock: FakeClock) -> None:
    first = await auth.login(asha.email, PASSWORD, client="c1")
    clock.advance(timedelta(minutes=10))
    second = await auth.refresh(first.refresh_token)
    assert second.refresh_token != first.refresh_token
    assert auth.tokens.verify(second.access_token).subject_id == asha.user_id
    third = await auth.refresh(second.refresh_token)
    assert third.refresh_token not in {first.refresh_token, second.refresh_token}


async def test_access_token_expires_but_refresh_renews_it(
    auth: AuthService, asha: UserRecord, clock: FakeClock, settings: Settings
) -> None:
    pair = await auth.login(asha.email, PASSWORD, client="c1")
    clock.advance(timedelta(seconds=settings.auth.access_ttl_s))
    with pytest.raises(InvalidTokenError, match="expired"):
        auth.tokens.verify(pair.access_token)
    renewed = await auth.refresh(pair.refresh_token)
    assert auth.tokens.verify(renewed.access_token).subject_id == asha.user_id


async def test_reusing_a_spent_refresh_token_revokes_the_family(
    auth: AuthService, asha: UserRecord
) -> None:
    first = await auth.login(asha.email, PASSWORD, client="c1")
    second = await auth.refresh(first.refresh_token)
    with pytest.raises(InvalidRefreshTokenError, match="reused"):
        await auth.refresh(first.refresh_token)  # replayed: assume stolen
    with pytest.raises(InvalidRefreshTokenError):
        await auth.refresh(second.refresh_token)  # the legitimate successor dies too


async def test_other_sessions_survive_a_revoked_family(auth: AuthService, asha: UserRecord) -> None:
    laptop = await auth.login(asha.email, PASSWORD, client="c1")
    phone = await auth.login(asha.email, PASSWORD, client="c2")
    await auth.logout(laptop.refresh_token)
    with pytest.raises(InvalidRefreshTokenError):
        await auth.refresh(laptop.refresh_token)
    await auth.refresh(phone.refresh_token)


async def test_refresh_token_expires(
    auth: AuthService, asha: UserRecord, clock: FakeClock, settings: Settings
) -> None:
    pair = await auth.login(asha.email, PASSWORD, client="c1")
    clock.advance(timedelta(seconds=settings.auth.refresh_ttl_s))
    with pytest.raises(InvalidRefreshTokenError, match="expired"):
        await auth.refresh(pair.refresh_token)


async def test_refresh_fails_for_deactivated_user(auth: AuthService, asha: UserRecord) -> None:
    pair = await auth.login(asha.email, PASSWORD, client="c1")
    await auth.update_user(asha.user_id, is_active=False)
    with pytest.raises(InvalidRefreshTokenError):
        await auth.refresh(pair.refresh_token)


async def test_unknown_refresh_token(auth: AuthService) -> None:
    with pytest.raises(InvalidRefreshTokenError):
        await auth.refresh("made-up")
    await auth.logout("made-up")  # logout is idempotent


# ------------------------------------------------------------------ database roles


async def test_role_mapping_sets_the_principals_db_role(
    auth: AuthService, asha: UserRecord
) -> None:
    await auth.set_db_role_mapping(Role.VIEWER, "sales_reader")
    pair = await auth.login(asha.email, PASSWORD, client="c1")
    assert auth.tokens.verify(pair.access_token).db_role == "sales_reader"


async def test_role_precedence_picks_one_db_role(auth: AuthService) -> None:
    await auth.set_db_role_mapping(Role.VIEWER, "viewer_ro")
    await auth.set_db_role_mapping(Role.ANALYST, "analyst_ro")
    await auth.set_db_role_mapping(Role.ADMIN, "admin_ro")
    assert await auth.db_role_for(frozenset({Role.VIEWER, Role.ANALYST})) == "analyst_ro"
    assert await auth.db_role_for(frozenset({Role.VIEWER, Role.ADMIN, Role.ANALYST})) == "admin_ro"
    assert await auth.db_role_for(frozenset({Role.APPROVER})) == "harness_ro"  # unmapped: default


async def test_mapping_change_applies_at_next_refresh(auth: AuthService, asha: UserRecord) -> None:
    pair = await auth.login(asha.email, PASSWORD, client="c1")
    await auth.set_db_role_mapping(Role.VIEWER, "sales_reader")
    assert auth.tokens.verify(pair.access_token).db_role == "harness_ro"
    renewed = await auth.refresh(pair.refresh_token)
    assert auth.tokens.verify(renewed.access_token).db_role == "sales_reader"


# ------------------------------------------------------------------ passwords and bootstrap


async def test_change_password(auth: AuthService, asha: UserRecord) -> None:
    with pytest.raises(InvalidCredentialsError):
        await auth.change_password(asha.user_id, "wrong password!!", "new strong password")
    await auth.change_password(asha.user_id, PASSWORD, "new strong password")
    await auth.login(asha.email, "new strong password", client="c1")


async def test_admin_reset_forces_a_change(auth: AuthService, asha: UserRecord) -> None:
    user = await auth.reset_password(asha.user_id, "temporary password 1")
    assert user.must_change_password


def _bootstrapped(settings: Settings, store: InMemoryUserStore, clock: FakeClock) -> AuthService:
    configured = settings.auth.model_copy(
        update={
            "bootstrap_admin_email": "root@example.in",
            "bootstrap_admin_password": SecretStr("bootstrap password"),
        }
    )
    return AuthService(store, configured, settings.app, clock)


async def test_bootstrap_admin_created_once(
    settings: Settings, store: InMemoryUserStore, clock: FakeClock
) -> None:
    auth = _bootstrapped(settings, store, clock)
    admin = await auth.ensure_bootstrap_admin()
    assert admin is not None
    assert admin.roles == {Role.ADMIN}
    assert admin.must_change_password
    assert await auth.ensure_bootstrap_admin() is None
    assert len(await store.list_users()) == 1
    await auth.login("root@example.in", "bootstrap password", client="c1")


async def test_no_bootstrap_when_an_admin_exists(
    settings: Settings, store: InMemoryUserStore, clock: FakeClock
) -> None:
    auth = _bootstrapped(settings, store, clock)
    await auth.create_user(
        email="ops@example.in", display_name="Ops", password=PASSWORD, roles=frozenset({Role.ADMIN})
    )
    assert await auth.ensure_bootstrap_admin() is None


async def test_no_bootstrap_without_configuration(auth: AuthService) -> None:
    assert await auth.ensure_bootstrap_admin() is None
