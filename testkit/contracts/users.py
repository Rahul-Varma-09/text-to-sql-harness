"""Contract for the UserStore port."""

import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from harness.core import ConflictError, LoginSession, Role, UserRecord, UserStore

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def user(**changes: Any) -> UserRecord:
    fields: dict[str, Any] = {
        "user_id": f"u:{secrets.token_hex(12)}",
        "display_name": "Asha Patil",
        "roles": frozenset({Role.VIEWER}),
        "last_login_at": NOW,
    }
    return UserRecord(**(fields | changes))


def session(**changes: Any) -> LoginSession:
    fields: dict[str, Any] = {
        "id_hash": secrets.token_hex(32),
        "user_id": f"u:{secrets.token_hex(12)}",
        "login_id": "emp10234",
        "display_name": "Asha Patil",
        "profile": {"city": "Mumbai", "fc_codes": ["FC101"]},
        "roles": frozenset({Role.ANALYST, Role.DOMAIN_HEAD}),
        "domains": frozenset({"sales"}),
        "granted_by": "clairvoyant-ai:product_analyst",
        "token": "enterprise-token",
        "logged_in_at": NOW,
        "last_used_at": NOW,
        "refresh_at": NOW + timedelta(hours=1, minutes=30),
    }
    return LoginSession(**(fields | changes))


class UserStoreContract:
    @pytest.fixture
    def store(self) -> UserStore:
        raise NotImplementedError("override the `store` fixture")

    def test_satisfies_the_port(self, store: UserStore) -> None:
        assert isinstance(store, UserStore)

    async def test_people_are_recorded_and_updated_newest_first(self, store: UserStore) -> None:
        asha = user()
        ravi = user(display_name="Ravi", last_login_at=NOW + timedelta(hours=1))
        await store.record_user(asha)
        await store.record_user(ravi)
        assert await store.get_user(asha.user_id) == asha
        assert await store.get_user("u:missing") is None
        promoted = asha.model_copy(
            update={
                "roles": frozenset({Role.DOMAIN_HEAD}),
                "domains": frozenset({"sales"}),
                "last_login_at": NOW + timedelta(hours=2),
            }
        )
        await store.record_user(promoted)
        listed = [u for u in await store.list_users() if u.user_id in {asha.user_id, ravi.user_id}]
        assert listed == [promoted, ravi]

    async def test_sessions_round_trip_and_delete(self, store: UserStore) -> None:
        s = session()
        await store.add_session(s)
        assert await store.get_session(s.id_hash) == s
        with pytest.raises(ConflictError):
            await store.add_session(s)
        await store.delete_session(s.id_hash)
        await store.delete_session(s.id_hash)  # idempotent
        assert await store.get_session(s.id_hash) is None

    async def test_replace_only_on_the_version_read(self, store: UserStore) -> None:
        s = session()
        await store.add_session(s)
        newer = s.model_copy(update={"token": "rotated", "version": 1})
        assert await store.replace_session(newer, expected_version=0)
        stale = s.model_copy(update={"token": "lost", "version": 1})
        assert not await store.replace_session(stale, expected_version=0)
        assert await store.get_session(s.id_hash) == newer
        gone = session()
        assert not await store.replace_session(gone, expected_version=0)

    async def test_unused_sessions_are_purged(self, store: UserStore) -> None:
        old = session(last_used_at=NOW - timedelta(days=2))
        fresh = session()
        await store.add_session(old)
        await store.add_session(fresh)
        assert await store.delete_sessions_unused_since(NOW - timedelta(days=1)) >= 1
        assert await store.get_session(old.id_hash) is None
        assert await store.get_session(fresh.id_hash) == fresh

    async def test_login_failures_count_in_a_window(self, store: UserStore) -> None:
        key = f"user:{secrets.token_hex(4)}"
        for minutes in (0, 5, 20):
            await store.add_login_failure(key, NOW + timedelta(minutes=minutes))
        assert await store.count_login_failures(key, NOW + timedelta(minutes=1)) == 2
        assert await store.count_login_failures("user:other", NOW) == 0
        await store.clear_login_failures(key)
        assert await store.count_login_failures(key, NOW) == 0

    async def test_db_role_mappings(self, store: UserStore) -> None:
        await store.set_db_role_mapping(Role.ANALYST, "harness_analyst")
        assert (await store.db_role_mappings())[Role.ANALYST] == "harness_analyst"
        await store.set_db_role_mapping(Role.ANALYST, None)
        assert Role.ANALYST not in await store.db_role_mappings()
