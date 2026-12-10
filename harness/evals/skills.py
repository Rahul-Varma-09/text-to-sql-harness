"""Skill scores from a golden-set run, for the skills registry's promotion gate (P9.1).

A run scores each skill version it used on the cases that called it: query-ir-generation
on the questions that generated a query, query-ir-delta on the follow-ups, and so on.
``record_skill_scores`` keeps them in a registry, which ``promote`` compares with the active
version's; a version is scored only when the registry holds the same content the run used
(its hash), and only from a whole run on the real model (``unscorable`` says why not)."""

from collections.abc import Iterable, Mapping
from typing import Final, Protocol

from harness.core import CoreModel
from harness.skills import SkillRegistry

EVAL_ACTOR: Final = "system:eval-runner"
"""Who records eval scores in the audit trail."""


class SkillScore(CoreModel):
    skill: str
    version: str
    content_hash: str
    purpose: str
    """The pipeline stage that follows the skill (``ir_delta``)."""
    cases: int
    """Cases that ran and called that stage."""
    correct: int

    @property
    def ref(self) -> str:
        return f"{self.skill}@{self.version}"

    @property
    def scores(self) -> dict[str, float]:
        return {"accuracy": self.correct / self.cases, "cases": float(self.cases)}


class _Case(Protocol):
    @property
    def skipped(self) -> bool: ...
    @property
    def correct(self) -> bool: ...
    @property
    def purposes(self) -> tuple[str, ...]: ...


class _Skill(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def version(self) -> str: ...
    @property
    def content_hash(self) -> str: ...


def score_skills(cases: Iterable[_Case], skills: Mapping[str, _Skill]) -> tuple[SkillScore, ...]:
    """``skills`` maps a pipeline stage (purpose) to the skill version it followed; a skill
    no case called gets no score."""
    ran = [c for c in cases if not c.skipped]
    scores = []
    for purpose, skill in sorted(skills.items(), key=lambda kv: kv[1].name):
        used = [c for c in ran if purpose in c.purposes]
        if used:
            scores.append(
                SkillScore(
                    skill=skill.name,
                    version=skill.version,
                    content_hash=skill.content_hash,
                    purpose=purpose,
                    cases=len(used),
                    correct=sum(c.correct for c in used),
                )
            )
    return tuple(scores)


def unscorable(mode: str, *, sampled: bool, skipped: int, stopped: bool) -> str | None:
    """Why a run's skill scores can't be kept, or None."""
    if mode == "oracle":
        return "the oracle's answers are scripted, not the model's"
    if sampled:
        return "only a sample of the set ran"
    if stopped or skipped:
        return "not every case ran"
    return None


async def record_skill_scores(
    registry: SkillRegistry, scores: Iterable[SkillScore], *, run: str
) -> list[str]:
    """Keep each score on its version; refuses (before recording any) when a version isn't
    registered or was registered with other content than the run used."""
    scores = list(scores)
    for score in scores:
        version = await registry.get(score.skill, score.version)  # raises when unknown
        if version.content_hash != score.content_hash:
            raise ValueError(
                f"{score.ref} is registered with other content ({version.content_hash[:12]}) "
                f"than the run used ({score.content_hash[:12]}); evaluate that version"
            )
    for score in scores:
        await registry.record_eval(score.skill, score.version, score.scores, run=run, by=EVAL_ACTOR)
    return [f"{s.ref}: accuracy {s.scores['accuracy']:.3f} on {s.cases} cases" for s in scores]
