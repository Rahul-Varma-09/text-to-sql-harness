"""The skills registry (P9.1): lifecycle transitions, hash mismatches refused, the promotion
gate, rollback, sync from SKILLS_DIR, and the audit trail."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.container import build_container
from app.factory import create_app
from harness.config import Settings
from harness.core import (
    FakeClock,
    InMemoryAuditLog,
    InMemorySkillStore,
    NotFoundError,
    SkillStatus,
)
from harness.observability import Telemetry
from harness.skills import (
    PROMOTE,
    REGISTER,
    ROLLBACK,
    LifecycleError,
    SkillError,
    SkillHashMismatchError,
    SkillRegistry,
    parse_pins,
)

T0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
NAME = "query-ir-generation"


def skill_md(version: str, body: str = "Write the QueryIR.", name: str = NAME) -> bytes:
    return (
        f"---\nname: {name}\ndescription: Writes QueryIR from a question.\n"
        f'metadata:\n  version: "{version}"\n---\n\n# IR\n\n{body}\n'
    ).encode()


class Rig:
    def __init__(self) -> None:
        self.store = InMemorySkillStore()
        self.audit = InMemoryAuditLog()
        self.clock = FakeClock(T0)
        self.registry = SkillRegistry(
            self.store, self.audit, self.clock, promote_metric="accuracy", promote_tolerance=0.01
        )

    async def at(self, version: str, *, status: SkillStatus = SkillStatus.CANDIDATE) -> None:
        self.clock.advance(timedelta(minutes=1))
        await self.registry.register(skill_md(version), by="user:asha", status=status)

    async def scored(self, version: str, accuracy: float) -> None:
        await self.registry.record_eval(
            NAME, version, {"accuracy": accuracy, "cost_per_answer": 0.001}, run="r", by="user:asha"
        )

    async def statuses(self) -> dict[str, SkillStatus]:
        return {v.version: v.status for v in await self.registry.versions(NAME)}


@pytest.fixture
def rig() -> Rig:
    return Rig()


# ------------------------------------------------------------------ registering and hashes


async def test_a_new_version_is_a_candidate_with_its_hash(rig: Rig) -> None:
    v = await rig.registry.register(skill_md("1.0.0"), by="user:asha")
    assert (v.ref, v.status, v.registered_by) == (
        f"{NAME}@1.0.0",
        SkillStatus.CANDIDATE,
        "user:asha",
    )
    assert len(v.content_hash) == 64
    assert v.content == skill_md("1.0.0").decode()


async def test_registering_the_same_content_again_changes_nothing(rig: Rig) -> None:
    first = await rig.registry.register(skill_md("1.0.0"), by="user:asha")
    again = await rig.registry.register(skill_md("1.0.0"), by="user:ravi")
    assert again == first
    assert len(await rig.audit.entries(action_prefix=REGISTER)) == 1


async def test_a_version_with_other_content_is_a_hash_mismatch(rig: Rig) -> None:
    await rig.registry.register(skill_md("1.0.0"), by="user:asha")
    with pytest.raises(SkillHashMismatchError, match=r"needs a new metadata\.version"):
        await rig.registry.register(skill_md("1.0.0", body="Something else."), by="user:asha")


async def test_stored_content_that_no_longer_matches_its_hash_is_refused(rig: Rig) -> None:
    v = await rig.registry.register(skill_md("1.0.0"), by="user:asha", status=SkillStatus.ACTIVE)
    tampered = v.model_copy(update={"content": v.content.replace("QueryIR", "SQL")})
    await rig.store.apply([(tampered, SkillStatus.ACTIVE)])
    with pytest.raises(SkillHashMismatchError, match="hashes to"):
        await rig.registry.active(NAME)


async def test_a_malformed_skill_is_refused(rig: Rig) -> None:
    with pytest.raises(SkillError, match=r"major\.minor\.patch"):
        await rig.registry.register(skill_md("one"), by="user:asha")


# ------------------------------------------------------------------ lifecycle


async def test_promotion_needs_eval_scores(rig: Rig) -> None:
    await rig.at("1.0.0")
    with pytest.raises(LifecycleError, match="no eval scores"):
        await rig.registry.promote(NAME, "1.0.0", by="user:asha")


async def test_promoting_retires_the_active_version(rig: Rig) -> None:
    await rig.at("1.0.0", status=SkillStatus.ACTIVE)
    await rig.scored("1.0.0", 0.95)
    await rig.at("1.1.0")
    await rig.scored("1.1.0", 0.97)
    promoted = await rig.registry.promote(NAME, "1.1.0", by="user:asha", note="better recall")
    assert promoted.status is SkillStatus.ACTIVE
    assert await rig.statuses() == {"1.0.0": SkillStatus.RETIRED, "1.1.0": SkillStatus.ACTIVE}
    assert (await rig.registry.active(NAME)).version == "1.1.0"
    entry = (await rig.audit.entries(action_prefix=PROMOTE))[0]
    assert (entry.subject, entry.actor, entry.note) == (
        f"skill:{NAME}@1.1.0",
        "user:asha",
        "better recall",
    )
    assert entry.details["replaced"] == "1.0.0"


async def test_a_worse_candidate_is_refused_unless_forced_with_a_note(rig: Rig) -> None:
    await rig.at("1.0.0", status=SkillStatus.ACTIVE)
    await rig.scored("1.0.0", 0.95)
    await rig.at("1.1.0")
    await rig.scored("1.1.0", 0.93)
    with pytest.raises(LifecycleError, match="below the active"):
        await rig.registry.promote(NAME, "1.1.0", by="user:asha")
    with pytest.raises(LifecycleError, match="needs a note"):
        await rig.registry.promote(NAME, "1.1.0", by="user:asha", force=True)
    forced = await rig.registry.promote(NAME, "1.1.0", by="user:asha", force=True, note="cheaper")
    assert forced.status is SkillStatus.ACTIVE
    entry = (await rig.audit.entries(action_prefix=PROMOTE))[0]
    assert entry.details["forced"] is True


async def test_within_the_tolerance_still_promotes(rig: Rig) -> None:
    await rig.at("1.0.0", status=SkillStatus.ACTIVE)
    await rig.scored("1.0.0", 0.95)
    await rig.at("1.1.0")
    await rig.scored("1.1.0", 0.945)  # tolerance 0.01
    assert (await rig.registry.promote(NAME, "1.1.0", by="user:asha")).status is SkillStatus.ACTIVE


async def test_rollback_restores_each_earlier_active_version_in_turn(rig: Rig) -> None:
    await rig.at("1.0.0", status=SkillStatus.ACTIVE)
    for version, score in (("1.0.0", 0.90),):
        await rig.scored(version, score)
    for version, score in (("1.1.0", 0.92), ("1.2.0", 0.94)):
        await rig.at(version)
        await rig.scored(version, score)
        rig.clock.advance(timedelta(minutes=1))
        await rig.registry.promote(NAME, version, by="user:asha")
    rig.clock.advance(timedelta(minutes=1))
    back = await rig.registry.rollback(NAME, by="user:ravi", note="answers got longer")
    assert back.version == "1.1.0"
    assert await rig.statuses() == {
        "1.0.0": SkillStatus.RETIRED,
        "1.1.0": SkillStatus.ACTIVE,
        "1.2.0": SkillStatus.ROLLED_BACK,
    }
    rig.clock.advance(timedelta(minutes=1))
    assert (await rig.registry.rollback(NAME, by="user:ravi")).version == "1.0.0"
    with pytest.raises(LifecycleError, match="no earlier active version"):
        await rig.registry.rollback(NAME, by="user:ravi")
    entry = (await rig.audit.entries(action_prefix=ROLLBACK))[-1]
    assert (entry.details["rolled_back"], entry.note) == ("1.2.0", "answers got longer")


async def test_a_rolled_back_or_withdrawn_version_cant_be_promoted(rig: Rig) -> None:
    await rig.at("1.0.0", status=SkillStatus.ACTIVE)
    await rig.at("1.1.0")
    await rig.registry.withdraw(NAME, "1.1.0", by="user:asha", note="wrong approach")
    with pytest.raises(LifecycleError, match="only a candidate or a retired version"):
        await rig.registry.promote(NAME, "1.1.0", by="user:asha", force=True, note="x")
    with pytest.raises(LifecycleError, match="only a candidate is withdrawn"):
        await rig.registry.withdraw(NAME, "1.0.0", by="user:asha")
    with pytest.raises(LifecycleError, match="isn't evaluated"):
        await rig.scored("1.1.0", 0.99)


async def test_a_retired_version_can_be_promoted_again(rig: Rig) -> None:
    await rig.at("1.0.0", status=SkillStatus.ACTIVE)
    await rig.scored("1.0.0", 0.95)
    await rig.at("1.1.0")
    await rig.scored("1.1.0", 0.96)
    await rig.registry.promote(NAME, "1.1.0", by="user:asha")
    await rig.registry.promote(NAME, "1.0.0", by="user:asha", force=True, note="back to stable")
    assert await rig.statuses() == {"1.0.0": SkillStatus.ACTIVE, "1.1.0": SkillStatus.RETIRED}


async def test_unknown_versions_and_skills_without_an_active_one(rig: Rig) -> None:
    with pytest.raises(NotFoundError):
        await rig.registry.promote(NAME, "9.9.9", by="user:asha")
    await rig.at("1.0.0")
    with pytest.raises(NotFoundError, match="no active version"):
        await rig.registry.active(NAME)
    with pytest.raises(LifecycleError, match="no active version to roll back"):
        await rig.registry.rollback(NAME, by="user:asha")


async def test_eval_scores_replace_the_last_run(rig: Rig) -> None:
    await rig.at("1.0.0")
    await rig.scored("1.0.0", 0.9)
    v = await rig.registry.record_eval(NAME, "1.0.0", {"accuracy": 0.97}, run="r2", by="user:asha")
    assert (v.eval_scores, v.eval_run, v.evaluated_at) == (
        {"accuracy": 0.97},
        "r2",
        rig.clock.now(),
    )


# ------------------------------------------------------------------ sync


def write(root: Path, name: str, raw: bytes) -> None:
    (root / name).mkdir(parents=True, exist_ok=True)
    (root / name / "SKILL.md").write_bytes(raw)


async def test_sync_registers_the_folder_and_activates_pins_once(rig: Rig, tmp_path: Path) -> None:
    write(tmp_path, NAME, skill_md("1.0.0"))
    write(tmp_path, "answer-composition", skill_md("2.0.0", name="answer-composition"))
    write(tmp_path, "broken", b"no frontmatter")
    pins = {NAME: "1.0.0", "answer-composition": "1.0.0", "gone": "1.0.0"}
    report = await rig.registry.sync(tmp_path, pins)
    assert sorted(report.registered) == ["answer-composition@2.0.0", f"{NAME}@1.0.0"]
    assert report.activated == [f"{NAME}@1.0.0"]  # answer-composition's pin isn't on disk
    assert "broken" in report.invalid
    assert report.unpinned_missing == ["answer-composition@1.0.0", "gone@1.0.0"]
    again = await rig.registry.sync(tmp_path, pins)
    assert (again.registered, again.activated) == ([], [])
    assert sorted(again.unchanged) == ["answer-composition@2.0.0", f"{NAME}@1.0.0"]


async def test_sync_leaves_a_promoted_version_alone(rig: Rig, tmp_path: Path) -> None:
    write(tmp_path, NAME, skill_md("1.0.0"))
    await rig.registry.sync(tmp_path, {NAME: "1.0.0"})
    await rig.scored("1.0.0", 0.9)
    write(tmp_path, NAME, skill_md("1.1.0", body="Better."))
    report = await rig.registry.sync(tmp_path, {NAME: "1.0.0"})
    assert report.registered == [f"{NAME}@1.1.0"]
    await rig.scored("1.1.0", 0.95)
    await rig.registry.promote(NAME, "1.1.0", by="user:asha")
    await rig.registry.sync(tmp_path, {NAME: "1.0.0"})  # the old pin doesn't take it back
    assert (await rig.registry.active(NAME)).version == "1.1.0"


async def test_sync_reports_a_skill_edited_without_a_new_version(rig: Rig, tmp_path: Path) -> None:
    write(tmp_path, NAME, skill_md("1.0.0"))
    first = await rig.registry.sync(tmp_path, {NAME: "1.0.0"})
    write(tmp_path, NAME, skill_md("1.0.0", body="Quietly changed."))
    report = await rig.registry.sync(tmp_path, {NAME: "1.0.0"})
    assert [m.ref for m in report.mismatched] == [f"{NAME}@1.0.0"]
    assert report.mismatched[0].registered_hash != report.mismatched[0].file_hash
    assert (await rig.registry.active(NAME)).content_hash == (
        await rig.registry.get(NAME, "1.0.0")
    ).content_hash
    assert first.activated == [f"{NAME}@1.0.0"]


async def test_the_catalog_lists_each_skill_with_its_active_version(rig: Rig) -> None:
    await rig.at("1.0.0", status=SkillStatus.ACTIVE)
    await rig.at("1.1.0")
    [summary] = await rig.registry.catalog()
    assert summary.name == NAME
    assert summary.active is not None
    assert summary.active.version == "1.0.0"
    assert [v.version for v in summary.versions] == ["1.0.0", "1.1.0"]


def test_the_app_registers_the_shipped_skills_at_startup(
    settings: Settings, telemetry: Telemetry
) -> None:
    container = build_container(settings, telemetry=telemetry)
    with TestClient(create_app(container=container)) as client:
        catalog = client.portal.call(container.skills_registry.catalog)  # type: ignore[union-attr]
    pins = parse_pins(settings.skills.pinned)
    assert {s.name: s.active.version for s in catalog if s.active} == pins


async def test_check_reports_what_sync_would_do_and_writes_nothing(
    rig: Rig, tmp_path: Path
) -> None:
    write(tmp_path, NAME, skill_md("1.0.0"))
    write(tmp_path, "answer-composition", skill_md("2.0.0", name="answer-composition"))
    pins = {NAME: "1.0.0", "gone": "1.0.0"}
    report = await rig.registry.check(tmp_path, pins)
    assert sorted(report.unregistered) == ["answer-composition@2.0.0", f"{NAME}@1.0.0"]
    assert report.unpinned_missing == [f"{NAME}@1.0.0", "gone@1.0.0"]
    assert await rig.registry.catalog() == []  # nothing registered
    await rig.registry.sync(tmp_path, {NAME: "1.0.0"})
    write(tmp_path, NAME, skill_md("1.0.0", body="Quietly changed."))
    after = await rig.registry.check(tmp_path, pins)
    assert (after.unregistered, after.unchanged) == ([], ["answer-composition@2.0.0"])
    assert [m.ref for m in after.mismatched] == [f"{NAME}@1.0.0"]


def test_without_startup_writes_the_app_registers_nothing(
    settings: Settings, telemetry: Telemetry, caplog: pytest.LogCaptureFixture
) -> None:
    read_only = settings.model_copy(
        update={"stores": settings.stores.model_copy(update={"meta_db_startup_writes": False})}
    )
    container = build_container(read_only, telemetry=telemetry)
    with TestClient(create_app(container=container)) as client:
        catalog = client.portal.call(container.skills_registry.catalog)  # type: ignore[union-attr]
    assert catalog == []  # the deployment SQL registers them, not the app
    missing = {r.args[0] for r in caplog.records if "isn't registered" in r.getMessage()}  # type: ignore[index]
    assert {f"{n}@{v}" for n, v in parse_pins(settings.skills.pinned).items()} <= missing
