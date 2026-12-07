"""Contract for the SkillStore port (P9.1): versions kept whole, never two active, changes
applied all or none and only from the status they were read in."""

from datetime import UTC, datetime, timedelta

import pytest

from harness.core import (
    ConcurrencyConflictError,
    ConflictError,
    SkillStatus,
    SkillStore,
    SkillVersion,
)

T0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


def version(
    v: str = "1.0.0",
    name: str = "query-ir-generation",
    *,
    status: SkillStatus = SkillStatus.CANDIDATE,
    age_h: float = 0,
) -> SkillVersion:
    return SkillVersion(
        name=name,
        version=v,
        content_hash=f"sha-{name}-{v}",
        description="Writes QueryIR.",
        content=f"---\nname: {name}\n---\nInstructions ₹ {v}\n",
        status=status,
        registered_at=T0 + timedelta(hours=age_h),
        registered_by="system:skills-sync",
    )


class SkillStoreContract:
    @pytest.fixture
    def store(self) -> SkillStore:
        raise NotImplementedError

    async def test_nothing_registered_yet(self, store: SkillStore) -> None:
        assert await store.names() == []
        assert await store.versions("query-ir-generation") == []
        assert await store.get("query-ir-generation", "1.0.0") is None

    async def test_a_version_comes_back_whole(self, store: SkillStore) -> None:
        v = version().model_copy(update={"eval_scores": {"accuracy": 0.97}, "eval_run": "r1"})
        await store.add(v)
        assert await store.get(v.name, v.version) == v

    async def test_versions_list_oldest_first_and_names_sorted(self, store: SkillStore) -> None:
        await store.add(version("1.1.0", age_h=2))
        await store.add(version("1.0.0"))
        await store.add(version("1.0.0", name="answer-composition", age_h=1))
        assert [v.version for v in await store.versions("query-ir-generation")] == [
            "1.0.0",
            "1.1.0",
        ]
        assert await store.names() == ["answer-composition", "query-ir-generation"]

    async def test_a_version_is_registered_once(self, store: SkillStore) -> None:
        await store.add(version())
        with pytest.raises(ConflictError):
            await store.add(version().model_copy(update={"content_hash": "other"}))

    async def test_changes_apply_all_together(self, store: SkillStore) -> None:
        old = version("1.0.0", status=SkillStatus.ACTIVE)
        new = version("1.1.0", age_h=1)
        await store.add(old)
        await store.add(new)
        await store.apply(
            [
                (
                    old.model_copy(update={"status": SkillStatus.RETIRED, "retired_at": T0}),
                    SkillStatus.ACTIVE,
                ),
                (
                    new.model_copy(update={"status": SkillStatus.ACTIVE, "activated_at": T0}),
                    SkillStatus.CANDIDATE,
                ),
            ]
        )
        statuses = {v.version: v.status for v in await store.versions(old.name)}
        assert statuses == {"1.0.0": SkillStatus.RETIRED, "1.1.0": SkillStatus.ACTIVE}

    async def test_a_stale_change_changes_nothing(self, store: SkillStore) -> None:
        old = version("1.0.0", status=SkillStatus.ACTIVE)
        new = version("1.1.0", age_h=1)
        await store.add(old)
        await store.add(new)
        with pytest.raises(ConcurrencyConflictError):
            await store.apply(
                [
                    (old.model_copy(update={"status": SkillStatus.RETIRED}), SkillStatus.ACTIVE),
                    (
                        new.model_copy(update={"status": SkillStatus.ACTIVE}),
                        SkillStatus.RETIRED,
                    ),  # it isn't
                ]
            )
        statuses = {v.version: v.status for v in await store.versions(old.name)}
        assert statuses == {"1.0.0": SkillStatus.ACTIVE, "1.1.0": SkillStatus.CANDIDATE}

    async def test_two_active_versions_are_refused(self, store: SkillStore) -> None:
        await store.add(version("1.0.0", status=SkillStatus.ACTIVE))
        new = version("1.1.0", age_h=1)
        await store.add(new)
        with pytest.raises(ConflictError):
            await store.apply(
                [(new.model_copy(update={"status": SkillStatus.ACTIVE}), SkillStatus.CANDIDATE)]
            )
        with pytest.raises(ConflictError):
            await store.add(version("2.0.0", status=SkillStatus.ACTIVE))
        assert (await store.get(new.name, "1.1.0")).status is SkillStatus.CANDIDATE  # type: ignore[union-attr]
