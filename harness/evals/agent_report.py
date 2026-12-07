"""Agent eval reports (P9.8): how many cases passed (per agent and per check), whether any run
went over its budget, and what an answer costs: tokens, model calls, steps and list-price
cost per answer, over the cases that ran (a replay reports the recorded runs' numbers)."""

import json
import statistics
from collections import defaultdict
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from harness.core import CoreModel
from harness.evals.agents import AgentCaseResult, AgentEvalRun
from harness.evals.report import Score


class AgentCost(CoreModel):
    answers: int
    tokens_per_answer: float | None
    agent_tokens_per_answer: float | None
    """The agent's own turns only, without the calls its tools make."""
    llm_calls_per_answer: float | None
    steps_per_answer: float | None
    cost_per_answer: Decimal | None
    """List price: what an answer costs live."""
    latency_p50_ms: float | None


class AgentSummary(CoreModel):
    cases: int
    ran: int
    skipped: int
    passed: Score
    by_agent: dict[str, Score]
    by_check: dict[str, Score]
    over_budget: tuple[str, ...]
    """Cases that took more steps or tokens than their budget allows."""
    cost: AgentCost
    cost_by_agent: dict[str, AgentCost]
    billed_total: Decimal


def _cost(cases: Sequence[AgentCaseResult]) -> AgentCost:
    def mean(values: Sequence[float]) -> float | None:
        return statistics.fmean(values) if values else None

    total = sum((c.cost for c in cases), Decimal(0))
    return AgentCost(
        answers=len(cases),
        tokens_per_answer=mean([float(c.tokens) for c in cases]),
        agent_tokens_per_answer=mean(
            [float(c.agent_input_tokens + c.agent_output_tokens) for c in cases]
        ),
        llm_calls_per_answer=mean([float(c.llm_calls) for c in cases]),
        steps_per_answer=mean([float(c.steps) for c in cases]),
        cost_per_answer=(total / len(cases)).quantize(Decimal("0.000001")) if cases else None,
        latency_p50_ms=statistics.median([float(c.latency_ms) for c in cases]) if cases else None,
    )


def summarise_agent_run(run: AgentEvalRun) -> AgentSummary:
    ran = [c for c in run.cases if not c.skipped]
    agents: dict[str, list[AgentCaseResult]] = defaultdict(list)
    checks: dict[str, list[bool]] = defaultdict(list)
    for case in ran:
        agents[case.agent].append(case)
        for check in case.checks:
            checks[check.name].append(check.ok)
    return AgentSummary(
        cases=len(run.cases),
        ran=len(ran),
        skipped=len(run.cases) - len(ran),
        passed=Score(correct=sum(c.passed for c in ran), total=len(ran)),
        by_agent={
            k: Score(correct=sum(c.passed for c in v), total=len(v))
            for k, v in sorted(agents.items())
        },
        by_check={k: Score(correct=sum(v), total=len(v)) for k, v in sorted(checks.items())},
        over_budget=tuple(c.id for c in ran if not c.within_budget),
        cost=_cost(ran),
        cost_by_agent={k: _cost(v) for k, v in sorted(agents.items())},
        billed_total=sum((c.billed for c in ran), Decimal(0)),
    )


def _pct(score: Score) -> str:
    if score.rate is None:
        return "n/a"
    return f"{score.rate * 100:.1f}% ({score.correct}/{score.total})"


def _num(value: float | Decimal | None, digits: int = 0) -> str:
    return "n/a" if value is None else f"{float(value):,.{digits}f}"


def agent_markdown(run: AgentEvalRun, summary: AgentSummary) -> str:
    lines = [
        f"# Agent eval: {run.set_name} ({run.mode})",
        "",
        f"Run {run.started_at:%Y-%m-%d %H:%M} to {run.finished_at:%H:%M} UTC. {summary.ran} of "
        f"{summary.cases} cases ran"
        + (f"; {summary.skipped} skipped" if summary.skipped else "")
        + (f" (stopped at the cost cap of {run.max_cost})" if run.stopped_for_budget else "")
        + ".",
    ]
    hand = sorted({c.id for c in run.cases if c.recorded == "hand-written"})
    if run.mode == "replay" and hand:
        lines += [
            "",
            f"> {len(hand)} recordings are hand-written ({', '.join(hand)}): their trajectories "
            "and token counts are illustrations until `make agent-eval-record` replaces them.",
        ]
    lines += [
        "",
        "## Results",
        "",
        "| Measure | Value |",
        "|---|---|",
        f"| Passed | {_pct(summary.passed)} |",
        f"| Over budget | {len(summary.over_budget)}"
        + (f" ({', '.join(summary.over_budget)})" if summary.over_budget else "")
        + " |",
        f"| Tokens per answer | {_num(summary.cost.tokens_per_answer)} (the agent's own "
        f"{_num(summary.cost.agent_tokens_per_answer)}) |",
        f"| Model calls per answer | {_num(summary.cost.llm_calls_per_answer, 1)} |",
        f"| Steps per answer | {_num(summary.cost.steps_per_answer, 1)} |",
        f"| Cost per answer (list price) | {_num(summary.cost.cost_per_answer, 6)} |",
        f"| Billed this run | {_num(summary.billed_total, 4)} |",
        "",
        "## By agent",
        "",
        "| Agent | Passed | Tokens per answer | Steps | Cost per answer |",
        "|---|---|---|---|---|",
    ]
    for agent, score in summary.by_agent.items():
        cost = summary.cost_by_agent[agent]
        lines.append(
            f"| {agent} | {_pct(score)} | {_num(cost.tokens_per_answer)} | "
            f"{_num(cost.steps_per_answer, 1)} | {_num(cost.cost_per_answer, 6)} |"
        )
    lines += ["", "## By check", "", "| Check | Passed |", "|---|---|"]
    lines += [f"| {k} | {_pct(v)} |" for k, v in summary.by_check.items()]
    lines += ["", "## Cases", "", "| Case | Agent | Status | Steps | Tools | Result |"]
    lines += ["|---|---|---|---|---|---|"]
    for c in run.cases:
        result = "skipped: " + c.reason if c.skipped else ("pass" if c.passed else c.reason)
        tools = " > ".join(c.tools) or "-"
        lines.append(
            f"| {c.id} | {c.agent} | {c.status or '-'} | {c.steps} | {tools} | "
            f"{result.replace('|', '/')} |"
        )
    return "\n".join(lines) + "\n"


def write_agent_report(
    run: AgentEvalRun, summary: AgentSummary, directory: Path
) -> tuple[Path, Path]:
    """``<set>-<mode>-<timestamp>.json`` (every case and check) and ``.md``."""
    directory.mkdir(parents=True, exist_ok=True)
    stem = f"{run.set_name}-{run.mode}-{run.started_at:%Y%m%dT%H%M%SZ}"
    data = {
        "run": json.loads(run.model_dump_json()),
        "summary": json.loads(summary.model_dump_json()),
    }
    json_path = directory / f"{stem}.json"
    json_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    md_path = directory / f"{stem}.md"
    md_path.write_text(agent_markdown(run, summary), encoding="utf-8")
    return json_path, md_path
