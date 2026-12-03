"""Golden question sets, the eval runner (oracle, replay, record, live) and reports against the
baseline of the system being replaced (P3.12)."""

from harness.evals.golden import (
    GoldenCase,
    GoldenSet,
    GoldenSetError,
    PriorTurn,
    load_golden_set,
)
from harness.evals.oracle import OracleMiss, oracle_responders
from harness.evals.report import (
    Baseline,
    BaselineError,
    Score,
    Summary,
    load_baseline,
    markdown,
    summarise_run,
    write_report,
)
from harness.evals.runner import CaseResult, EvalRun, EvalRunner, Mode
from harness.evals.score import compare_rows, normalise

__all__ = [
    "Baseline",
    "BaselineError",
    "CaseResult",
    "EvalRun",
    "EvalRunner",
    "GoldenCase",
    "GoldenSet",
    "GoldenSetError",
    "Mode",
    "OracleMiss",
    "PriorTurn",
    "Score",
    "Summary",
    "compare_rows",
    "load_baseline",
    "load_golden_set",
    "markdown",
    "normalise",
    "oracle_responders",
    "summarise_run",
    "write_report",
]
