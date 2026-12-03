"""Contract for the UserStore port."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from harness.core import (
    ConflictError,
    NotFoundError,
    RefreshSession,
    Role,
    UserRecord,
    UserStore,
)

NOW = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)


def user(**changes: Any) -> UserRecord:
    fields: dict[str, Any] = {
        "user_id": f"u-{uuid4().hex[:8]}",
        "email": f"{uuid4().hex[:8]}@example.in",
        "display_name": "Asha",
        "password_hash": "$argon2id$fake",
        "roles": frozenset({Role.VIEWER}),
        "created_at": NOW,
        "updated_at": NOW,
    }
    return UserRecord(**(fields | changes))


def session(user_id: str, family_id: str, **changes: Any) -> RefreshSession:
    fields: dict[str, Any] = {
        "session_id": uuid4().hex,
        "family_id": family_id,
        "user_id": user_id,
        "token_hash": uuid4().hex,
        "issued_at": NOW,
        "expires_at": NOW + timedelta(days=7),
    }
    return RefreshSession(**(fields | changes))


class UserStoreContract:
    @pytest.fixture
    def store(self) -> UserStore:
        raise NotImplementedError("override the `store` fixture")

    def test_satisfies_the_port(self, store: UserStore) -> None:
        assert isinstance(store, UserStore)

    async def test_add_get_and_find_case_insensitively(self, store: UserStore) -> None:
        asha = user(email="Asha@Example.IN")
        await store.add_user(asha)
        assert await store.get_user(asha.user_id) == asha
        assert await store.find_user_by_email("ASHA@example.in") == asha
        assert await store.get_user("missing") is None
        assert await store.find_user_by_email("nobody@example.in") is None

    async def test_duplicate_email_conflicts(self, store: UserStore) -> None:
        await store.add_user(user(email="dup@example.in"))
        with pytest.raises(ConflictError):
            await store.add_user(user(email="DUP@example.in"))

    async def test_update_replaces_and_checks(self, store: UserStore) -> None:
        a, b = user(), user()
        await store.add_user(a)
        await store.add_user(b)
        changed = a.model_copy(update={"roles": frozenset({Role.ADMIN}), "failed_logins": 2})
        await store.update_user(changed)
        assert await store.get_user(a.user_id) == changed
        with pytest.raises(ConflictError):
            await store.update_user(a.model_copy(update={"email": b.email}))
        with pytest.raises(NotFoundError):
            await store.update_user(user())

    async def test_list_is_ordered_by_email(self, store: UserStore) -> None:
        for email in ("zed@example.in", "amy@example.in", "kai@example.in"):
            await store.add_user(user(email=email))
        emails = [u.email for u in await store.list_users()]
        assert emails == sorted(emails)
        assert {"zed@example.in", "amy@example.in", "kai@example.in"} <= set(emails)

    async def test_sessions_round_trip(self, store: UserStore) -> None:
        owner = user()
        await store.add_user(owner)
        first = session(owner.user_id, "fam")
        await store.add_session(first)
        assert await store.get_session_by_token_hash(first.token_hash) == first
        rotated = first.model_copy(update={"revoked_at": NOW, "replaced_by": "next"})
        await store.update_session(rotated)
        assert await store.get_session_by_token_hash(first.token_hash) == rotated
        with pytest.raises(NotFoundError):
            await store.update_session(session(owner.user_id, "fam"))

    async def test_revoke_family_touches_only_unrevoked_family_members(
        self, store: UserStore
    ) -> None:
        owner = user()
        await store.add_user(owner)
        live = [session(owner.user_id, "fam-a"), session(owner.user_id, "fam-a")]
        already = session(owner.user_id, "fam-a", revoked_at=NOW - timedelta(hours=1))
        other = session(owner.user_id, "fam-b")
        for s in (*live, already, other):
            await store.add_session(s)
        assert await store.revoke_session_family("fam-a", NOW) == 2
        for s in live:
            stored = await store.get_session_by_token_hash(s.token_hash)
            assert stored is not None
            assert stored.revoked_at == NOW
        kept = await store.get_session_by_token_hash(already.token_hash)
        assert kept is not None
        assert kept.revoked_at == NOW - timedelta(hours=1)
        untouched = await store.get_session_by_token_hash(other.token_hash)
        assert untouched is not None
        assert untouched.revoked_at is None

    async def test_db_role_mappings(self, store: UserStore) -> None:
        await store.set_db_role_mapping(Role.ADMIN, "harness_admin_ro")
        await store.set_db_role_mapping(Role.ANALYST, "harness_analyst")
        assert await store.db_role_mappings() == {
            Role.ADMIN: "harness_admin_ro",
            Role.ANALYST: "harness_analyst",
        }
        await store.set_db_role_mapping(Role.ANALYST, None)
        assert await store.db_role_mappings() == {Role.ADMIN: "harness_admin_ro"}
