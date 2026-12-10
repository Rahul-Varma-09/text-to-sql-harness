"""Skill scores from a golden-set run, kept in the skills registry for promotion (P9.1)."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app import skill_scores
from harness.core import FakeClock, InMemoryAuditLog, InMemorySkillStore, NotFoundError
from harness.evals import (
    EVAL_ACTOR,
    CaseResult,
    EvalRun,
    SkillScore,
    record_skill_scores,
    score_skills,
    unscorable,
)
from harness.query import Outcome
from harness.skills import SkillRegistry, parse_skill

T0 = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
IR, DELTA = "query-ir-generation", "query-ir-delta"


def skill_md(name: str, version: str, body: str = "Write the QueryIR.") -> bytes:
    return (
        f"---\nname: {name}\ndescription: A query skill.\n"
        f'metadata:\n  version: "{version}"\n---\n\n# Skill\n\n{body}\n'
    ).encode()


@dataclass(frozen=True)
class Case:
    purposes: tuple[str, ...]
    correct: bool = True
    skipped: bool = False


def _case(id_: str, purposes: tuple[str, ...], correct: bool) -> CaseResult:
    return CaseResult(
        id=id_,
        question="q",
        tags=(),
        expected=Outcome.ANSWERED,
        expected_lane="L1",
        correct=correct,
        purposes=purposes,
    )


def test_each_skill_is_scored_on_the_cases_that_called_it() -> None:
    ir = parse_skill(skill_md(IR, "1.2.0"), "ir", name=IR)
    delta = parse_skill(skill_md(DELTA, "1.2.0"), "delta", name=DELTA)
    compose = parse_skill(skill_md("answer-composition", "1.0.0"), "c", name="answer-composition")
    cases = [
        Case(("answer_composition", "ir_generation")),
        Case(("ir_generation",), correct=False),
        Case(("answer_composition", "ir_delta")),
        Case(("ir_delta",), correct=False),
        Case(("ir_delta",), skipped=True),  # never ran
        Case(()),  # refused before any model call
    ]
    scores = score_skills(
        cases, {"ir_generation": ir, "ir_delta": delta, "answer_composition": compose}
    )
    assert [(s.ref, s.correct, s.cases) for s in scores] == [
        ("answer-composition@1.0.0", 2, 2),
        ("query-ir-delta@1.2.0", 1, 2),
        ("query-ir-generation@1.2.0", 1, 2),
    ]
    assert scores[1].scores == {"accuracy": 0.5, "cases": 2.0}
    assert scores[1].content_hash == delta.content_hash
    assert score_skills([Case(())], {"ir_generation": ir}) == ()  # unused: no score


@pytest.mark.parametrize(
    ("mode", "sampled", "skipped", "stopped", "why"),
    [
        ("replay", False, 0, False, None),
        ("live", False, 0, False, None),
        ("oracle", False, 0, False, "the oracle's answers are scripted, not the model's"),
        ("live", True, 0, False, "only a sample of the set ran"),
        ("live", False, 2, True, "not every case ran"),
    ],
)
def test_only_a_whole_run_on_the_model_scores_skills(
    mode: str, sampled: bool, skipped: int, stopped: bool, why: str | None
) -> None:
    assert unscorable(mode, sampled=sampled, skipped=skipped, stopped=stopped) == why


async def _registry() -> SkillRegistry:
    registry = SkillRegistry(
        InMemorySkillStore(),
        InMemoryAuditLog(),
        FakeClock(T0),
        promote_metric="accuracy",
        promote_tolerance=0.0,
    )
    await registry.register(skill_md(IR, "1.1.0"), by="u")
    await registry.promote(IR, "1.1.0", by="u", note="first", force=True)
    await registry.register(skill_md(IR, "1.2.0", "Bridges are fine."), by="u")
    return registry


def _score(version: str = "1.2.0", body: str = "Bridges are fine.", correct: int = 9) -> SkillScore:
    skill = parse_skill(skill_md(IR, version, body), "ir", name=IR)
    return SkillScore(
        skill=IR,
        version=version,
        content_hash=skill.content_hash,
        purpose="ir_generation",
        cases=10,
        correct=correct,
    )


async def test_recorded_scores_let_a_candidate_be_promoted() -> None:
    registry = await _registry()
    await record_skill_scores(registry, [_score("1.1.0", "Write the QueryIR.", 8)], run="old")
    lines = await record_skill_scores(registry, [_score()], run="clickhouse_v1-replay-x")
    assert lines == ["query-ir-generation@1.2.0: accuracy 0.900 on 10 cases"]
    version = await registry.get(IR, "1.2.0")
    assert (version.eval_scores["accuracy"], version.eval_run) == (0.9, "clickhouse_v1-replay-x")
    promoted = await registry.promote(IR, "1.2.0", by="user:asha")  # no force needed
    assert promoted.version == "1.2.0"
    assert EVAL_ACTOR.startswith("system:")


async def test_a_version_registered_with_other_content_is_not_scored() -> None:
    registry = await _registry()
    with pytest.raises(ValueError, match="registered with other content"):
        await record_skill_scores(registry, [_score(body="Something else.")], run="r")
    assert not (await registry.get(IR, "1.2.0")).eval_scores
    with pytest.raises(NotFoundError):
        await record_skill_scores(registry, [_score("9.0.0")], run="r")


def _report(tmp_path: Path, run: EvalRun) -> Path:
    path = tmp_path / "clickhouse_v1-replay-20261210T090000Z.json"
    path.write_text(json.dumps({"run": json.loads(run.model_dump_json())}), encoding="utf-8")
    return path


def _run(**update: object) -> EvalRun:
    return EvalRun(
        set_name="clickhouse_v1",
        engine="clickhouse",
        mode="replay",
        started_at=T0,
        finished_at=T0,
        cases=(_case("ch-001", ("ir_generation",), True),),
        skills=(_score(),),
    ).model_copy(update=update)


def test_a_sampled_report_is_not_saved(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert skill_scores.main([str(_report(tmp_path, _run(sampled=True)))]) == 1
    assert "only a sample of the set ran" in capsys.readouterr().out


def test_a_report_without_skill_scores_is_not_saved(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert skill_scores.main([str(_report(tmp_path, _run(skills=())))]) == 1
    assert "scores no skill versions" in capsys.readouterr().out
