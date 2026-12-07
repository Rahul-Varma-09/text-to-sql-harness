"""Progressive disclosure (P9.2): only active skill versions are listed and loaded; the
pipeline's skill slots follow the registry's active versions; the governed tools serve both."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.container import build_container
from app.factory import create_app
from harness.config import Settings
from harness.core import (
    FakeClock,
    FakeLlmClient,
    InMemoryAuditLog,
    InMemorySkillStore,
    LlmMessage,
    NotFoundError,
    Principal,
    PrincipalKind,
    Role,
    SkillStatus,
)
from harness.forecast import ForecastExplainer
from harness.governance import Decision
from harness.observability import Telemetry
from harness.skills import (
    ActiveSkill,
    SkillHashMismatchError,
    SkillLoader,
    SkillRegistry,
    load_skill,
    parse_pins,
)

T0 = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
REPO = Path(__file__).resolve().parents[3]
RCA, GROWTH = "root-cause-analysis", "growth-playbooks"


def skill_md(name: str, version: str, body: str = "Do the work.") -> bytes:
    return (
        f"---\nname: {name}\ndescription: {name.replace('-', ' ').capitalize()}, when asked.\n"
        f'metadata:\n  version: "{version}"\n---\n\n# {name}\n\n{body}\n'
    ).encode()


class Rig:
    def __init__(self) -> None:
        self.clock = FakeClock(T0)
        self.registry = SkillRegistry(
            InMemorySkillStore(),
            InMemoryAuditLog(),
            self.clock,
            promote_metric="accuracy",
            promote_tolerance=0.0,
        )
        self.loader = SkillLoader(self.registry)

    async def add(
        self, name: str, version: str, status: SkillStatus, body: str = "Do the work."
    ) -> None:
        self.clock.advance(timedelta(minutes=1))
        await self.registry.register(skill_md(name, version, body), by="user:asha", status=status)

    async def promote(self, name: str, version: str) -> None:
        self.clock.advance(timedelta(minutes=1))
        await self.registry.record_eval(name, version, {"accuracy": 0.99}, run="r", by="user:asha")
        await self.registry.promote(name, version, by="user:asha")


@pytest.fixture
async def rig() -> Rig:
    rig = Rig()
    await rig.add(RCA, "1.0.0", SkillStatus.ACTIVE, "Version one.")
    await rig.add(RCA, "1.1.0", SkillStatus.CANDIDATE, "Version two.")
    await rig.add(GROWTH, "0.1.0", SkillStatus.CANDIDATE)  # nothing active yet
    return rig


# ------------------------------------------------------------------ listing and loading


async def test_only_active_versions_are_listed(rig: Rig) -> None:
    cards = await rig.loader.list_skills()
    assert [(c.name, c.version) for c in cards] == [(RCA, "1.0.0")]
    assert cards[0].description == "Root cause analysis, when asked."
    assert await rig.loader.list_skills([GROWTH]) == []


async def test_only_the_active_version_is_loaded(rig: Rig) -> None:
    skill = await rig.loader.load_skill(RCA)
    assert (skill.version, skill.instructions) == ("1.0.0", f"# {RCA}\n\nVersion one.")
    with pytest.raises(NotFoundError, match="no active version"):
        await rig.loader.load_skill(GROWTH)  # a candidate is never loaded
    with pytest.raises(NotFoundError):
        await rig.loader.load_skill("no-such-skill")


async def test_promotion_and_rollback_change_what_is_loaded(rig: Rig) -> None:
    await rig.promote(RCA, "1.1.0")
    assert (await rig.loader.load_skill(RCA)).version == "1.1.0"
    assert [c.version for c in await rig.loader.list_skills()] == ["1.1.0"]
    rig.clock.advance(timedelta(minutes=1))
    await rig.registry.rollback(RCA, by="user:ravi")
    assert (await rig.loader.load_skill(RCA)).version == "1.0.0"


async def test_a_tampered_active_version_is_never_loaded(rig: Rig) -> None:
    active = await rig.registry.get(RCA, "1.0.0")
    edited = active.model_copy(update={"content": active.content.replace("one", "evil")})
    await rig.registry._store.apply([(edited, SkillStatus.ACTIVE)])
    with pytest.raises(SkillHashMismatchError):
        await rig.loader.load_skill(RCA)


# ------------------------------------------------------------------ slots


async def test_slots_follow_the_registry(rig: Rig) -> None:
    active = await rig.loader.load_skill(RCA)
    slot = ActiveSkill(active.model_copy(update={"version": "0.9.0", "content_hash": "disk"}))
    assert await rig.loader.refresh({RCA: slot}) == [f"{RCA}@1.0.0"]  # the pinned file, replaced
    await rig.promote(RCA, "1.1.0")
    assert await rig.loader.refresh({RCA: slot}) == [f"{RCA}@1.1.0"]
    assert (slot.ref, slot.instructions) == (f"{RCA}@1.1.0", f"# {RCA}\n\nVersion two.")
    assert await rig.loader.refresh({RCA: slot}) == []  # nothing changed


async def test_a_skill_without_an_active_version_keeps_its_slot(rig: Rig) -> None:
    growth = (await rig.loader.load_skill(RCA)).model_copy(update={"name": GROWTH})
    slot = ActiveSkill(growth)
    assert await rig.loader.refresh({GROWTH: slot}) == []
    assert slot.current == growth


def test_a_slot_holds_one_skill() -> None:
    from harness.skills import parse_skill

    slot = ActiveSkill(parse_skill(skill_md(RCA, "1.0.0"), "test"))
    with pytest.raises(ValueError, match="can't hold"):
        slot.set(parse_skill(skill_md(GROWTH, "1.0.0"), "test"))


async def test_a_component_reads_its_slot_on_every_call(settings: Settings) -> None:
    pins = parse_pins(settings.skills.pinned)
    disk = load_skill(REPO / settings.skills.dir, "forecast-explainer", pins)
    slot = ActiveSkill(disk)
    explainer = ForecastExplainer(
        FakeLlmClient({}), slot, max_tokens=100, repair_max=0, grouping="international", currency=""
    )
    messages = [LlmMessage(role="user", content="facts")]
    assert explainer.request(messages).system == disk.instructions
    slot.set(
        disk.model_copy(update={"version": "1.1.0", "instructions": "Newer.", "content_hash": "x"})
    )
    assert explainer.request(messages).system == "Newer."


# ------------------------------------------------------------------ the app


def test_the_app_points_every_slot_at_the_active_version_at_startup(
    settings: Settings, telemetry: Telemetry
) -> None:
    container = build_container(settings, telemetry=telemetry)
    with TestClient(create_app(container=container)) as client:
        portal = client.portal
        assert portal is not None
        for name, slot in container.skill_slots.items():
            active = portal.call(container.skills_registry.active, name)
            assert (slot.version, slot.content_hash) == (active.version, active.content_hash)


async def test_refreshing_swaps_a_promoted_version_into_the_pipeline(
    settings: Settings, telemetry: Telemetry
) -> None:
    container = build_container(settings, telemetry=telemetry)
    await container.sync_skills()
    await container.refresh_skills()
    style_before = container.semantic_cache._style()  # type: ignore[operator]
    registry = container.skills_registry
    for name in ("insight-narration", "answer-composition"):
        await registry.register(skill_md(name, "9.0.0", "Newer instructions."), by="user:asha")
        await registry.record_eval(name, "9.0.0", {"accuracy": 1.0}, run="r", by="user:asha")
        await registry.promote(name, "9.0.0", by="user:asha", force=True, note="test")
    changed = await container.refresh_skills()
    assert sorted(changed) == ["answer-composition@9.0.0", "insight-narration@9.0.0"]
    narrator_request = container.narrator.request([LlmMessage(role="user", content="facts")])
    assert narrator_request.system == "# insight-narration\n\nNewer instructions."
    # answers written with the old composition skill are no longer served from the cache
    assert container.semantic_cache._style() != style_before  # type: ignore[operator]


# ------------------------------------------------------------------ the governed tools


async def test_agents_list_then_load_skills_through_the_gateway(
    settings: Settings, telemetry: Telemetry
) -> None:
    container = build_container(settings, telemetry=telemetry)
    await container.sync_skills()
    asha = Principal(
        subject_id="asha",
        kind=PrincipalKind.USER,
        display_name="Asha",
        roles=frozenset({Role.ANALYST}),
    )
    issued = await container.tool_tokens.issue(
        asha, frozenset({"skills.*"}), budget_units=10, by=asha
    )
    listed = await container.gateway.call(issued.token, "skills.list_skills", {})
    assert listed.decision is Decision.ALLOWED
    output: Any = listed.output
    names = [s["name"] for s in output["skills"]]
    assert set(names) == set(parse_pins(settings.skills.pinned))
    assert all("instructions" not in s for s in output["skills"])  # only the cards
    loaded = await container.gateway.call(
        issued.token, "skills.load_skill", {"name": "forecast-explainer"}
    )
    assert loaded.decision is Decision.ALLOWED
    skill: Any = loaded.output
    assert skill["instructions"].startswith("# Forecast explanation")
    assert skill["version"] == parse_pins(settings.skills.pinned)["forecast-explainer"]
    missing = await container.gateway.call(issued.token, "skills.load_skill", {"name": "nope"})
    assert missing.decision is Decision.FAILED
