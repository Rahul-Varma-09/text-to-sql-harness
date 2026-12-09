"""P10.7 the release gate: a build at the recorded numbers passes; a regressed one (accuracy
down, fewer correct than the recording, tokens up, an agent over budget, a report missing) is
blocked, and ``python -m app.release_gate`` exits 1 on it. The shipped gates file is valid."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from app.release_gate import check_release, main, newest_report, set_name
from harness.config import Settings
from harness.evals import (
    AgentCost,
    AgentGate,
    AgentSummary,
    GateVerdict,
    GoldenGate,
    ReleaseGates,
    Score,
    Summary,
    gate_markdown,
    load_gates,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
GATES = REPO_ROOT / "evals/gates.yaml"


def _golden(correct: int = 109, *, total: int = 110, tokens: float = 10_400) -> Summary:
    return Summary(
        cases=total,
        ran=total,
        skipped=0,
        accuracy=Score(correct=correct, total=total),
        lane_accuracy=Score(correct=total, total=total),
        by_outcome={},
        by_tag={},
        tokens_per_answer=tokens,
        tokens_median=tokens,
        tokens_p90=tokens,
        llm_calls_per_answer=3.0,
        cost_total=Decimal(0),
        cost_per_answer=Decimal(0),
        latency_p50_ms=500.0,
        latency_p90_ms=900.0,
        fallbacks=0,
    )


def _agents(passed: int = 5, *, over_budget: tuple[str, ...] = ()) -> AgentSummary:
    cost = AgentCost(
        answers=5,
        tokens_per_answer=13_500.0,
        agent_tokens_per_answer=11_500.0,
        llm_calls_per_answer=3.8,
        steps_per_answer=2.4,
        cost_per_answer=Decimal("0.0267"),
        latency_p50_ms=700.0,
    )
    return AgentSummary(
        cases=5,
        ran=5,
        skipped=0,
        passed=Score(correct=passed, total=5),
        by_agent={},
        by_check={},
        over_budget=over_budget,
        cost=cost,
        cost_by_agent={},
        billed_total=Decimal(0),
    )


def _gates() -> ReleaseGates:
    return ReleaseGates(
        golden={
            "replay": GoldenGate(
                min_accuracy=0.97, max_drop=0, max_tokens_per_answer=12_000, max_fallbacks=1
            )
        },
        agents={
            "replay": AgentGate(
                min_pass_rate=1.0,
                max_tokens_per_answer=16_000,
                max_cost_per_answer=Decimal("0.035"),
            )
        },
    )


def _write(directory: Path, name: str, summary: Summary | AgentSummary) -> Path:
    path = directory / f"{name}.json"
    path.write_text(json.dumps({"summary": json.loads(summary.model_dump_json())}))
    return path


def _verdict(
    tmp_path: Path,
    golden: Summary | None,
    agents: AgentSummary | None,
    *,
    recorded: int | None = 109,
) -> GateVerdict:
    return check_release(
        _gates(),
        "replay",
        golden_report=_write(tmp_path, "golden", golden) if golden else None,
        agent_report=_write(tmp_path, "agents", agents) if agents else None,
        recorded_correct=recorded,
    )


def test_a_build_at_the_recorded_numbers_passes(tmp_path: Path) -> None:
    verdict = _verdict(tmp_path, _golden(), _agents())
    assert verdict.passed, gate_markdown(verdict)


def test_a_regressed_build_is_blocked(tmp_path: Path) -> None:
    verdict = _verdict(tmp_path, _golden(correct=100, tokens=15_000), _agents())
    assert not verdict.passed
    assert {c.name for c in verdict.failures} == {
        "accuracy",
        "drop from the recording",
        "tokens per answer",
    }
    assert "BLOCKED" in gate_markdown(verdict)


def test_one_answer_fewer_than_the_recording_is_blocked(tmp_path: Path) -> None:
    """Above the accuracy floor, but the recording answered it: the harness lost an answer."""
    verdict = _verdict(tmp_path, _golden(correct=108), _agents())
    assert [c.name for c in verdict.failures] == ["drop from the recording"]


def test_replay_without_a_recording_is_blocked(tmp_path: Path) -> None:
    verdict = _verdict(tmp_path, _golden(), _agents(), recorded=None)
    assert [c.actual for c in verdict.failures] == ["no recording"]


def test_an_agent_failing_or_over_budget_is_blocked(tmp_path: Path) -> None:
    verdict = _verdict(tmp_path, _golden(), _agents(passed=4, over_budget=("an-03",)))
    assert {c.name for c in verdict.failures} == {"cases passed", "over budget"}


def test_a_missing_report_is_blocked(tmp_path: Path) -> None:
    verdict = _verdict(tmp_path, None, _agents())
    assert [(c.suite, c.name) for c in verdict.failures] == [("golden set", "report")]


def test_the_newest_report_of_a_set_and_mode_is_read(tmp_path: Path) -> None:
    for stem in ("s-replay-20261201T000000Z", "s-replay-20261202T000000Z", "s-live-20261203T0Z"):
        (tmp_path / f"{stem}.json").write_text("{}")
    assert newest_report(tmp_path, "s", "replay") == tmp_path / "s-replay-20261202T000000Z.json"
    assert newest_report(tmp_path, "other", "replay") is None


def test_the_shipped_gates_file_covers_both_suites_and_modes() -> None:
    gates = load_gates(GATES)
    assert set(gates.golden) == set(gates.agents) == {"replay", "live"}
    replay = gates.golden["replay"]
    assert replay.max_drop == 0  # a replay reproduces the recording exactly
    assert replay.min_accuracy >= gates.golden["live"].min_accuracy
    assert gates.agents["replay"].min_pass_rate == 1.0


def test_the_command_exits_1_on_a_regressed_build(
    tmp_path: Path, settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    golden_name = set_name(REPO_ROOT / settings.evals.golden_set)
    agent_name = set_name(REPO_ROOT / settings.evals.agent_set)
    reports = tmp_path / "reports"
    reports.mkdir()
    _write(reports, f"{agent_name}-replay-20261209T000000Z", _agents())
    _write(reports, f"{golden_name}-replay-20261209T000000Z", _golden(correct=90))
    summary = tmp_path / "summary.md"
    code = main(["--reports", str(reports), "--gates", str(GATES), "--summary", str(summary)])
    assert code == 1
    assert "Release gate failed: golden set accuracy" in capsys.readouterr().out
    assert "## Release gate (replay): BLOCKED" in summary.read_text()

    _write(reports, f"{golden_name}-replay-20261209T000001Z", _golden())
    assert main(["--reports", str(reports), "--gates", str(GATES)]) == 0
