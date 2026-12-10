"""Eval reports (P3.12): the numbers the Phase 3 exit gate records, and the comparison with
the system the harness replaces ("Architecture 1"), whose numbers are measured on that system
and written into the baseline file by hand.

Accuracy counts every case that ran (skipped cases are left out and reported); tokens, model
calls, cost and latency are per answer, over the cases that ran."""

import json
import statistics
from collections import defaultdict
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path

import yaml
from pydantic import ValidationError

from harness.core import CoreModel, HarnessError
from harness.evals.runner import CaseResult, EvalRun


class Score(CoreModel):
    correct: int
    total: int

    @property
    def rate(self) -> float | None:
        return self.correct / self.total if self.total else None


class Summary(CoreModel):
    cases: int
    ran: int
    skipped: int
    accuracy: Score
    lane_accuracy: Score
    by_outcome: dict[str, Score]
    by_tag: dict[str, Score]
    tokens_per_answer: float | None
    tokens_median: float | None
    tokens_p90: float | None
    llm_calls_per_answer: float | None
    cost_total: Decimal
    cost_per_answer: Decimal | None
    latency_p50_ms: float | None
    latency_p90_ms: float | None
    fallbacks: int


class Baseline(CoreModel):
    """Numbers measured on the system being replaced, on the same questions."""

    system: str
    measured_on: date | None = None
    cases: int | None = None
    accuracy: float | None = None
    tokens_per_answer: float | None = None
    cost_per_answer: Decimal | None = None
    notes: str = ""


class BaselineError(HarnessError):
    """The baseline file is malformed."""


def _percentile(values: Sequence[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(share * (len(ordered) - 1))))
    return float(ordered[index])


def summarise_run(run: EvalRun) -> Summary:
    ran = [c for c in run.cases if not c.skipped]
    by_outcome: dict[str, list[CaseResult]] = defaultdict(list)
    by_tag: dict[str, list[CaseResult]] = defaultdict(list)
    for case in ran:
        by_outcome[case.expected.value].append(case)
        for tag in case.tags:
            by_tag[tag].append(case)

    def score(group: Sequence[CaseResult]) -> Score:
        return Score(correct=sum(c.correct for c in group), total=len(group))

    tokens = [float(c.tokens) for c in ran]
    latency = [float(c.latency_ms) for c in ran]
    cost = sum((c.cost for c in ran), Decimal(0))
    return Summary(
        cases=len(run.cases),
        ran=len(ran),
        skipped=len(run.cases) - len(ran),
        accuracy=score(ran),
        lane_accuracy=Score(correct=sum(c.lane_correct for c in ran), total=len(ran)),
        by_outcome={k: score(v) for k, v in sorted(by_outcome.items())},
        by_tag={k: score(v) for k, v in sorted(by_tag.items())},
        tokens_per_answer=statistics.fmean(tokens) if tokens else None,
        tokens_median=statistics.median(tokens) if tokens else None,
        tokens_p90=_percentile(tokens, 0.9),
        llm_calls_per_answer=statistics.fmean(c.llm_calls for c in ran) if ran else None,
        cost_total=cost,
        cost_per_answer=(cost / len(ran)).quantize(Decimal("0.000001")) if ran else None,
        latency_p50_ms=_percentile(latency, 0.5),
        latency_p90_ms=_percentile(latency, 0.9),
        fallbacks=sum(1 for c in ran if c.fallback),
    )


def load_baseline(path: Path | None) -> Baseline | None:
    """None when no file is configured or it holds no numbers yet."""
    if path is None or not path.is_file():
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        baseline = Baseline.model_validate(data)
    except (yaml.YAMLError, ValidationError) as exc:
        raise BaselineError(f"{path}: {exc}") from exc
    measured = (baseline.accuracy, baseline.tokens_per_answer, baseline.cost_per_answer)
    return baseline if any(v is not None for v in measured) else None


def _pct(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate * 100:.1f}%"


def _num(value: float | Decimal | None, digits: int = 0) -> str:
    return "n/a" if value is None else f"{float(value):,.{digits}f}"


def markdown(run: EvalRun, summary: Summary, baseline: Baseline | None) -> str:
    a = summary.accuracy
    lines = [
        f"# Eval: {run.set_name} ({run.mode})",
        "",
        f"Run {run.started_at:%Y-%m-%d %H:%M} to {run.finished_at:%H:%M} UTC, engine "
        f"{run.engine}. {summary.ran} of {summary.cases} cases ran"
        + (f"; {summary.skipped} skipped" if summary.skipped else "")
        + (f" (stopped at the cost cap of {run.max_cost})" if run.stopped_for_budget else "")
        + (" (STOPPED: the model stopped answering; not a measurement)" * run.stopped_unreachable)
        + ".",
    ]
    if run.mode == "oracle":
        lines += [
            "",
            "> Oracle mode: the model's answers are the golden set's own. Accuracy here checks the "
            "pipeline and the reference queries, not a model; tokens are a stand-in count.",
        ]
    lines += [
        "",
        "## Results",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Accuracy | {_pct(a.rate)} ({a.correct}/{a.total}) |",
        f"| Lane accuracy | {_pct(summary.lane_accuracy.rate)} |",
        f"| Tokens per answer | {_num(summary.tokens_per_answer)} (median "
        f"{_num(summary.tokens_median)}, p90 {_num(summary.tokens_p90)}) |",
        f"| Model calls per answer | {_num(summary.llm_calls_per_answer, 2)} |",
        f"| Cost per answer | {_num(summary.cost_per_answer, 6)} "
        f"(total {_num(summary.cost_total, 4)}) |",
        f"| Latency | p50 {_num(summary.latency_p50_ms)} ms, "
        f"p90 {_num(summary.latency_p90_ms)} ms |",
        f"| Template fallbacks | {summary.fallbacks} |",
        "",
        "## Against the baseline",
        "",
    ]
    if baseline is None:
        lines.append(
            "No baseline recorded yet: measure Architecture 1 on the same questions and fill in "
            "the baseline file (`EVAL_BASELINE_FILE`)."
        )
    else:

        def delta(ours: float | None, theirs: float | None, unit: str = "", digits: int = 1) -> str:
            if ours is None or theirs is None:
                return "n/a"
            change = ours - theirs
            return f"{change:+,.{digits}f}{unit}"

        ours_acc = a.rate * 100 if a.rate is not None else None
        theirs_acc = baseline.accuracy * 100 if baseline.accuracy is not None else None
        ours_cost = float(summary.cost_per_answer) if summary.cost_per_answer is not None else None
        theirs_cost = (
            float(baseline.cost_per_answer) if baseline.cost_per_answer is not None else None
        )
        lines += [
            f"{baseline.system}, measured {baseline.measured_on or 'on an unrecorded date'}"
            + (f" on {baseline.cases} cases" if baseline.cases else "")
            + (f". {baseline.notes}" if baseline.notes else "."),
            "",
            "| Measure | Harness | Baseline | Change |",
            "|---|---|---|---|",
            f"| Accuracy | {_pct(a.rate)} | {_pct(baseline.accuracy)} | "
            f"{delta(ours_acc, theirs_acc, ' pts')} |",
            f"| Tokens per answer | {_num(summary.tokens_per_answer)} | "
            f"{_num(baseline.tokens_per_answer)} | "
            f"{delta(summary.tokens_per_answer, baseline.tokens_per_answer, digits=0)} |",
            f"| Cost per answer | {_num(summary.cost_per_answer, 6)} | "
            f"{_num(baseline.cost_per_answer, 6)} | {delta(ours_cost, theirs_cost, digits=6)} |",
        ]
    lines += ["", "## By expected outcome", "", "| Outcome | Correct |", "|---|---|"]
    lines += [
        f"| {k} | {v.correct}/{v.total} ({_pct(v.rate)}) |" for k, v in summary.by_outcome.items()
    ]
    lines += ["", "## By tag", "", "| Tag | Correct |", "|---|---|"]
    lines += [
        f"| {k} | {v.correct}/{v.total} ({_pct(v.rate)}) |" for k, v in summary.by_tag.items()
    ]
    if run.skills:
        lines += ["", "## By skill version", "", "| Skill | Stage | Correct |", "|---|---|---|"]
        lines += [
            f"| {s.ref} | {s.purpose} | {s.correct}/{s.cases} ({_pct(s.correct / s.cases)}) |"
            for s in run.skills
        ]
    wrong = [c for c in run.cases if not c.correct and not c.skipped]
    lines += ["", f"## Cases not correct ({len(wrong)})", ""]
    if wrong:
        lines += ["| Case | Question | Lane | Why |", "|---|---|---|---|"]
        lines += [
            f"| {c.id} | {c.question} | {c.lane or '-'} (want {c.expected_lane}) | "
            f"{c.reason.replace('|', '/')} |"
            for c in wrong
        ]
    else:
        lines.append("Every case that ran is correct.")
    return "\n".join(lines) + "\n"


def write_report(
    run: EvalRun, summary: Summary, baseline: Baseline | None, directory: Path
) -> tuple[Path, Path]:
    """``<set>-<mode>-<timestamp>.json`` (every case) and ``.md`` (the readable report)."""
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"{run.set_name}-{run.mode}-{run.started_at:%Y%m%dT%H%M%SZ}"
    data = {
        "run": json.loads(run.model_dump_json()),
        "summary": json.loads(summary.model_dump_json()),
        "baseline": json.loads(baseline.model_dump_json()) if baseline else None,
    }
    json_path = directory / f"{stem}.json"
    json_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    md_path = directory / f"{stem}.md"
    md_path.write_text(markdown(run, summary, baseline), encoding="utf-8")
    return json_path, md_path
