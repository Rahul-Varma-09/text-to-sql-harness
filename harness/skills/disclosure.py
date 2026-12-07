"""Progressive disclosure (P9.2): what a model is told about skills comes in two steps.
``list_skills`` gives each active skill's name, version and one-line description: enough to
choose, at a few tokens a skill. ``load_skill`` gives one skill's full instructions, when it is
chosen. Only **active** versions are ever listed or loaded, their content checked against the
hash they were registered with; a candidate, a retired or a rolled-back version never is.

The app's own pipeline (IR generation, follow-ups, composition, narration, forecast
explanations) holds each skill in an ``ActiveSkill`` slot: filled from the pinned SKILL.md when
the app is built, then switched to the registry's active version once it starts, and again
whenever a promotion or a rollback changes it, so the running app follows the registry
without a restart.
"""

import logging
from collections.abc import Iterable, Mapping
from typing import Protocol

from harness.core import CoreModel, NotFoundError
from harness.skills.loader import Skill, parse_skill
from harness.skills.registry import SkillRegistry

log = logging.getLogger(__name__)


class SkillText(Protocol):
    """What a component reads of its skill: a ``Skill``, or an ``ActiveSkill`` slot."""

    @property
    def name(self) -> str: ...

    @property
    def version(self) -> str: ...

    @property
    def description(self) -> str: ...

    @property
    def instructions(self) -> str: ...

    @property
    def content_hash(self) -> str: ...

    @property
    def ref(self) -> str: ...


class ActiveSkill:
    """A skill slot a running component reads on every call; ``set`` swaps what's in it."""

    def __init__(self, skill: Skill) -> None:
        self._skill = skill

    @property
    def current(self) -> Skill:
        return self._skill

    def set(self, skill: Skill) -> None:
        if skill.name != self._skill.name:
            raise ValueError(f"slot for {self._skill.name} can't hold {skill.name}")
        self._skill = skill

    @property
    def name(self) -> str:
        return self._skill.name

    @property
    def version(self) -> str:
        return self._skill.version

    @property
    def description(self) -> str:
        return self._skill.description

    @property
    def instructions(self) -> str:
        return self._skill.instructions

    @property
    def content_hash(self) -> str:
        return self._skill.content_hash

    @property
    def ref(self) -> str:
        return self._skill.ref


class SkillCard(CoreModel):
    """A skill as ``list_skills`` shows it: enough to decide whether to load it."""

    name: str
    version: str
    description: str


class SkillLoader:
    def __init__(self, registry: SkillRegistry) -> None:
        self._registry = registry

    async def list_skills(self, names: Iterable[str] | None = None) -> list[SkillCard]:
        """Every skill with an active version (only ``names``, when given), by name."""
        wanted = set(names) if names is not None else None
        cards = []
        for summary in await self._registry.catalog():
            if summary.active is None or (wanted is not None and summary.name not in wanted):
                continue
            cards.append(
                SkillCard(
                    name=summary.name,
                    version=summary.active.version,
                    description=summary.active.description,
                )
            )
        return cards

    async def load_skill(self, name: str) -> Skill:
        """The active version of ``name`` in full (``NotFoundError`` when it has none)."""
        active = await self._registry.active(name)  # hash-checked
        return parse_skill(active.content.encode("utf-8"), active.ref, name=name)

    async def refresh(self, slots: Mapping[str, ActiveSkill]) -> list[str]:
        """Put each slot's active version in it; the refs that changed. A skill with no
        active version keeps what it has (logged)."""
        changed = []
        for name, slot in slots.items():
            try:
                skill = await self.load_skill(name)
            except NotFoundError:
                log.warning("skill %s has no active version; keeping %s", name, slot.ref)
                continue
            if skill.content_hash != slot.content_hash:
                changed.append(skill.ref)
            slot.set(skill)
        return changed
