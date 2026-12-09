"""Release gates (P10.7): the numbers a build must reach before it ships, checked against the
reports of an eval run.

The thresholds live in a committed file (``EVAL_GATES_FILE``, ``evals/gates.yaml``), one block
per suite (the golden set, the agents) and per mode: ``replay`` runs on every push for free
(the recorded answers, so a change that breaks retrieval, planning, the validator or the
composer shows up as wrong answers), ``live`` runs nightly on the quick sample (the model as it
is today). A suite whose report is missing fails its gate: a gate that cannot see the numbers
does not pass the build."""

from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path
from typing import Literal

import yaml
from pydantic import Field, NonNegativeInt, ValidationError

from harness.core import CoreModel, HarnessError
from harness.evals.agent_report import AgentSummary
from harness.evals.report import Summary

GateMode = Literal["replay", "live"]


class GateError(HarnessError):
    """The gates file is missing or malformed."""


class GoldenGate(CoreModel):
    """What a golden-set run must reach."""

    min_accuracy: float = Field(ge=0, le=1)
    """Correct answers over the cases that ran."""
    max_drop: NonNegativeInt | None = None
    """Correct answers fewer than the recorded run (``<set>.recorded.json``) at most; only
    meaningful when the whole recorded set ran (replay)."""
    max_tokens_per_answer: float | None = Field(default=None, gt=0)
    max_cost_per_answer: Decimal | None = Field(default=None, ge=0)
    """Billed cost per answer (a replay bills nothing, so leave it out there)."""
    max_fallbacks: NonNegativeInt | None = None
    """Answers that fell back to the template narration."""
    max_skipped: NonNegativeInt = 0
    """Cases skipped at the cost cap."""


class AgentGate(CoreModel):
    """What an agent-eval run must reach."""

    min_pass_rate: float = Field(ge=0, le=1)
    max_over_budget: NonNegativeInt = 0
    """Cases over their step or token budget."""
    max_tokens_per_answer: float | None = Field(default=None, gt=0)
    max_cost_per_answer: Decimal | None = Field(default=None, ge=0)
    """List price per answer, replayed calls included."""
    max_skipped: NonNegativeInt = 0


class ReleaseGates(CoreModel):
    golden: dict[GateMode, GoldenGate]
    agents: dict[GateMode, AgentGate]


class GateCheck(CoreModel):
    suite: str
    name: str
    limit: str
    actual: str
    passed: bool


class GateVerdict(CoreModel):
    mode: GateMode
    checks: tuple[GateCheck, ...]

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(c.passed for c in self.checks)

    @property
    def failures(self) -> tuple[GateCheck, ...]:
        return tuple(c for c in self.checks if not c.passed)


def load_gates(path: Path) -> ReleaseGates:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise GateError(f"the gates file {path} cannot be read: {exc.strerror}") from exc
    except yaml.YAMLError as exc:
        raise GateError(f"the gates file {path} is not valid YAML: {exc}") from exc
    try:
        return ReleaseGates.model_validate(raw)
    except ValidationError as exc:
        raise GateError(f"the gates file {path} is malformed: {exc}") from exc


def _rate(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.2%}"


def _at_most(
    suite: str, name: str, actual: float | Decimal | None, limit: float | Decimal | None
) -> list[GateCheck]:
    if limit is None:
        return []
    return [
        GateCheck(
            suite=suite,
            name=name,
            limit=f"<= {limit:,.6g}",
            actual="unknown" if actual is None else f"{actual:,.6g}",
            passed=actual is not None and actual <= limit,
        )
    ]


def missing_report(suite: str) -> GateCheck:
    return GateCheck(suite=suite, name="report", limit="present", actual="missing", passed=False)


def gate_golden(
    suite: str, summary: Summary, gate: GoldenGate, *, recorded_correct: int | None
) -> tuple[GateCheck, ...]:
    """``recorded_correct``: correct answers of the recorded run, for ``max_drop``."""
    rate = summary.accuracy.rate
    checks = [
        GateCheck(
            suite=suite,
            name="cases ran",
            limit="> 0",
            actual=str(summary.ran),
            passed=summary.ran > 0,
        ),
        GateCheck(
            suite=suite,
            name="accuracy",
            limit=f">= {gate.min_accuracy:.2%}",
            actual=f"{_rate(rate)} ({summary.accuracy.correct}/{summary.accuracy.total})",
            passed=rate is not None and rate >= gate.min_accuracy,
        ),
        GateCheck(
            suite=suite,
            name="skipped at the cost cap",
            limit=f"<= {gate.max_skipped}",
            actual=str(summary.skipped),
            passed=summary.skipped <= gate.max_skipped,
        ),
    ]
    if gate.max_drop is not None:
        if recorded_correct is None:
            checks.append(
                GateCheck(
                    suite=suite,
                    name="drop from the recording",
                    limit=f"<= {gate.max_drop}",
                    actual="no recording",
                    passed=False,
                )
            )
        else:
            drop = recorded_correct - summary.accuracy.correct
            checks.append(
                GateCheck(
                    suite=suite,
                    name="drop from the recording",
                    limit=f"<= {gate.max_drop}",
                    actual=f"{max(drop, 0)} (recorded {recorded_correct} correct)",
                    passed=drop <= gate.max_drop,
                )
            )
    checks += _at_most(
        suite, "tokens per answer", summary.tokens_per_answer, gate.max_tokens_per_answer
    )
    checks += _at_most(suite, "cost per answer", summary.cost_per_answer, gate.max_cost_per_answer)
    if gate.max_fallbacks is not None:
        checks += _at_most(suite, "template fallbacks", summary.fallbacks, gate.max_fallbacks)
    return tuple(checks)


def gate_agents(suite: str, summary: AgentSummary, gate: AgentGate) -> tuple[GateCheck, ...]:
    rate = summary.passed.rate
    checks = [
        GateCheck(
            suite=suite,
            name="cases ran",
            limit="> 0",
            actual=str(summary.ran),
            passed=summary.ran > 0,
        ),
        GateCheck(
            suite=suite,
            name="cases passed",
            limit=f">= {gate.min_pass_rate:.2%}",
            actual=f"{_rate(rate)} ({summary.passed.correct}/{summary.passed.total})",
            passed=rate is not None and rate >= gate.min_pass_rate,
        ),
        GateCheck(
            suite=suite,
            name="over budget",
            limit=f"<= {gate.max_over_budget}",
            actual=f"{len(summary.over_budget)}"
            + (f" ({', '.join(summary.over_budget)})" if summary.over_budget else ""),
            passed=len(summary.over_budget) <= gate.max_over_budget,
        ),
        GateCheck(
            suite=suite,
            name="skipped at the cost cap",
            limit=f"<= {gate.max_skipped}",
            actual=str(summary.skipped),
            passed=summary.skipped <= gate.max_skipped,
        ),
    ]
    checks += _at_most(
        suite, "tokens per answer", summary.cost.tokens_per_answer, gate.max_tokens_per_answer
    )
    checks += _at_most(
        suite, "cost per answer", summary.cost.cost_per_answer, gate.max_cost_per_answer
    )
    return tuple(checks)


def gate_markdown(verdict: GateVerdict, reports: Sequence[Path] = ()) -> str:
    head = "passed" if verdict.passed else "BLOCKED"
    lines = [
        f"## Release gate ({verdict.mode}): {head}",
        "",
        "| Suite | Check | Actual | Limit | |",
        "|---|---|---|---|---|",
    ]
    lines += [
        f"| {c.suite} | {c.name} | {c.actual} | {c.limit} | {'pass' if c.passed else 'FAIL'} |"
        for c in verdict.checks
    ]
    if reports:
        lines += ["", "Reports: " + ", ".join(f"`{p}`" for p in reports)]
    return "\n".join(lines) + "\n"
