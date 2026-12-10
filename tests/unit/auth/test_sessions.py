"""SessionService (T1): enterprise login, role mapping, lockout, token refresh, expiry and
logout, with the in-memory enterprise service and store and a fake clock."""

from datetime import UTC, datetime, timedelta

import pytest

from harness.auth import (
    LockedOutError,
    NotPermittedError,
    SessionInvalidError,
    SessionService,
    grant_for,
    pseudonym,
)
from harness.config import Settings
from harness.core import (
    AuthUnavailableError,
    FakeClock,
    InMemoryEnterpriseAuth,
    InMemoryUserStore,
    LoginRefusedError,
    Role,
)

T0 = datetime(2026, 12, 10, 9, 30, tzinfo=UTC)
APPOWNER = "clairvoyant-ai:appowner"
BOSE = "clairvoyant-ai:bose_analyst"
PRODUCT = "clairvoyant-ai:product_analyst"


class Rig:
    def __init__(self, settings: Settings, domains: frozenset[str]) -> None:
        self.clock = FakeClock(T0)
        self.enterprise = InMemoryEnterpriseAuth()
        self.store = InMemoryUserStore()
        self.settings = settings.auth

        async def listed() -> frozenset[str]:
            return domains

        self.service = SessionService(
            self.store, self.enterprise, settings.auth, self.clock, domains=listed
        )

    def later(self, **delta: float) -> None:
        self.clock.advance(timedelta(**delta))


@pytest.fixture
def rig(settings: Settings) -> Rig:
    rig = Rig(settings, frozenset({"sales", "operations"}))
    rig.enterprise.add("emp1", "pw-owner", [APPOWNER], full_name="Asha Patil", city="Mumbai")
    rig.enterprise.add("emp2", "pw-bose", [BOSE])
    rig.enterprise.add("emp3", "pw-product", [PRODUCT])
    rig.enterprise.add("emp4", "pw-other", ["other-app:admin", "clairvoyant-ai:intern"])
    return rig


async def test_each_enterprise_role_gets_its_harness_roles(rig: Rig) -> None:
    _, owner = await rig.service.login("emp1", "pw-owner", client="c")
    assert owner.roles == {
        Role.ADMIN,
        Role.DATA_ENGINEER,
        Role.DATA_STEWARD,
        Role.APPROVER,
        Role.ANALYST,
        Role.DOMAIN_HEAD,
    }
    assert owner.domains == {"sales", "operations"}  # heads every domain
    assert owner.granted_by == APPOWNER
    assert owner.display_name == "Asha Patil"
    _, bose = await rig.service.login("emp2", "pw-bose", client="c")
    assert bose.roles == {Role.VIEWER}
    assert bose.domains == frozenset()
    _, product = await rig.service.login("emp3", "pw-product", client="c")
    assert product.roles == {Role.ANALYST, Role.DOMAIN_HEAD}
    assert product.domains == {"sales", "operations"}


async def test_an_account_without_a_configured_role_is_refused(rig: Rig) -> None:
    with pytest.raises(NotPermittedError, match="none of the roles"):
        await rig.service.login("emp4", "pw-other", client="c")
    assert await rig.store.list_users() == ()


def test_roles_compare_in_lower_case_and_a_star_matches_any_role() -> None:
    role_map: dict[str, tuple[Role, ...]] = {
        "clairvoyant-ai:*": (Role.VIEWER,),
        "x:admin": (Role.ADMIN,),
    }
    grant = grant_for(role_map, frozenset({"clairvoyant-ai:intern"}))
    assert grant is not None
    assert grant.roles == {Role.VIEWER}
    assert grant_for(role_map, frozenset({"x:viewer"})) is None
    both = grant_for(role_map, frozenset({"x:admin", "clairvoyant-ai:y"}))
    assert both is not None
    assert both.roles == {Role.VIEWER, Role.ADMIN}


async def test_enterprise_roles_are_read_in_lower_case(settings: Settings) -> None:
    rig = Rig(settings, frozenset({"sales"}))
    rig.enterprise.add("emp9", "pw", {"Clairvoyant-AI": ["BOSE_Analyst"]})
    _, session = await rig.service.login("emp9", "pw", client="c")
    assert session.roles == {Role.VIEWER}


async def test_users_are_pseudonymous(rig: Rig, settings: Settings) -> None:
    _, session = await rig.service.login("emp1", "pw-owner", client="c")
    key = settings.auth.pseudonym_key.get_secret_value()
    assert session.user_id == pseudonym(key, "emp1") == pseudonym(key, " Emp1 ")
    assert session.user_id.startswith("u:")
    assert len(session.user_id) == 26
    assert "emp1" not in session.user_id.lower()
    principal = await rig.service.principal(session)
    assert principal.subject_id == session.user_id
    (person,) = await rig.service.list_users()
    assert person.user_id == session.user_id
    assert person.display_name == "Asha Patil"


async def test_the_session_id_is_not_stored_and_the_token_stays_server_side(rig: Rig) -> None:
    session_id, session = await rig.service.login("emp1", "pw-owner", client="c")
    assert await rig.store.get_session(session_id) is None
    assert session.id_hash != session_id
    assert session.token not in session.model_dump_json(exclude={"token"})
    assert (await rig.service.current(session_id)).user_id == session.user_id


async def test_wrong_passwords_lock_the_user_id(rig: Rig) -> None:
    for _ in range(rig.settings.lockout_per_user):
        with pytest.raises(LoginRefusedError):
            await rig.service.login("emp2", "wrong", client="10.0.0.1")
    with pytest.raises(LockedOutError) as locked:
        await rig.service.login("emp2", "pw-bose", client="10.0.0.2")  # even the right one
    assert locked.value.retry_after_s == rig.settings.lockout_window_s
    rig.later(seconds=rig.settings.lockout_window_s + 1)
    await rig.service.login("emp2", "pw-bose", client="10.0.0.2")


async def test_one_client_guessing_many_ids_is_locked(rig: Rig) -> None:
    for n in range(rig.settings.lockout_per_client):
        with pytest.raises(LoginRefusedError):
            await rig.service.login(f"nobody{n}", "x", client="10.9.9.9")
    with pytest.raises(LockedOutError):
        await rig.service.login("emp1", "pw-owner", client="10.9.9.9")
    await rig.service.login("emp1", "pw-owner", client="10.0.0.3")


async def test_the_token_is_validated_after_the_session_period(rig: Rig) -> None:
    rig.enterprise.rotate = True
    session_id, first = await rig.service.login("emp3", "pw-product", client="c")
    rig.later(hours=1)
    assert (await rig.service.current(session_id)).token == first.token
    assert rig.enterprise.calls.count("validate") == 0
    rig.later(minutes=31)
    refreshed = await rig.service.current(session_id)
    assert rig.enterprise.calls.count("validate") == 1
    assert refreshed.token != first.token
    assert refreshed.refreshed_at == rig.clock.now()
    assert refreshed.refresh_at == rig.clock.now() + timedelta(hours=1.5)


async def test_a_token_the_service_ended_ends_the_session(rig: Rig) -> None:
    session_id, _ = await rig.service.login("emp3", "pw-product", client="c")
    rig.enterprise.end("emp3")
    rig.later(hours=2)
    with pytest.raises(SessionInvalidError):
        await rig.service.current(session_id)
    with pytest.raises(SessionInvalidError):  # and it is gone
        await rig.service.current(session_id)


async def test_an_outage_keeps_the_session_and_retries_next_time(rig: Rig) -> None:
    session_id, _ = await rig.service.login("emp3", "pw-product", client="c")
    rig.later(hours=2)
    rig.enterprise.down = True
    kept = await rig.service.current(session_id)
    assert kept.refreshed_at is None
    assert kept.refreshing_until is None
    rig.enterprise.down = False
    assert (await rig.service.current(session_id)).refreshed_at == rig.clock.now()


async def test_one_refresh_at_a_time(rig: Rig) -> None:
    session_id, session = await rig.service.login("emp3", "pw-product", client="c")
    rig.later(hours=2)
    # another request has just claimed the refresh: this one carries on without validating
    claimed = session.model_copy(
        update={"refreshing_until": rig.clock.now() + timedelta(seconds=10), "version": 1}
    )
    assert await rig.store.replace_session(claimed, expected_version=0)
    await rig.service.current(session_id)
    assert rig.enterprise.calls.count("validate") == 0


async def test_an_unused_session_expires(rig: Rig) -> None:
    session_id, _ = await rig.service.login("emp2", "pw-bose", client="c")
    rig.later(hours=23)
    await rig.service.current(session_id)  # used: the 24 hours start again
    rig.later(hours=23, minutes=59)
    await rig.service.current(session_id)
    rig.later(hours=24, seconds=1)
    with pytest.raises(SessionInvalidError):
        await rig.service.current(session_id)


async def test_logout_ends_the_token_there_and_the_session_here(rig: Rig) -> None:
    session_id, _ = await rig.service.login("emp2", "pw-bose", client="c")
    await rig.service.logout(session_id)
    assert "logout" in rig.enterprise.calls
    with pytest.raises(SessionInvalidError):
        await rig.service.current(session_id)
    await rig.service.logout(session_id)  # idempotent


async def test_logout_still_works_when_the_service_is_down(rig: Rig) -> None:
    session_id, _ = await rig.service.login("emp2", "pw-bose", client="c")
    rig.enterprise.down = True
    await rig.service.logout(session_id)
    with pytest.raises(SessionInvalidError):
        await rig.service.current(session_id)


async def test_an_outage_at_login_is_reported(rig: Rig) -> None:
    rig.enterprise.down = True
    with pytest.raises(AuthUnavailableError):
        await rig.service.login("emp1", "pw-owner", client="c")


async def test_a_domain_head_with_no_domains_yet_isnt_one(settings: Settings) -> None:
    rig = Rig(settings, frozenset())
    rig.enterprise.add("emp3", "pw", [PRODUCT])
    _, session = await rig.service.login("emp3", "pw", client="c")
    assert session.roles == {Role.ANALYST}


async def test_database_role_follows_the_mapping(rig: Rig) -> None:
    session_id, session = await rig.service.login("emp3", "pw-product", client="c")
    await rig.service.set_db_role_mapping(Role.ANALYST, "harness_analyst")
    assert (await rig.service.principal(session)).db_role == "harness_analyst"
    await rig.service.set_db_role_mapping(Role.DOMAIN_HEAD, "harness_head")
    current = await rig.service.current(session_id)
    assert (await rig.service.principal(current)).db_role == "harness_head"  # ranks first


async def test_expired_sessions_are_purged(rig: Rig) -> None:
    await rig.service.login("emp2", "pw-bose", client="c")
    rig.later(hours=25)
    assert await rig.service.purge() == 1
