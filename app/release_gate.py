"""The release gate (P10.7): ``python -m app.release_gate`` checks an eval run's reports against
the committed thresholds and exits 1 when the build must not ship.

    python -m app.release_gate --mode replay --reports .cache/gate   # make release-gate
    python -m app.release_gate --mode live --reports .cache/gate     # make release-gate-live

It reads the newest ``<set>-<mode>-*.json`` of the golden set (``EVAL_GOLDEN_SET``) and of the
agents' set (``EVAL_AGENT_SET``) in ``--reports``, and for ``max_drop`` the golden set's
``<set>.recorded.json``. The thresholds come from ``--gates`` (``evals/gates.yaml``). The
verdict is printed and, with ``--summary`` (CI passes ``$GITHUB_STEP_SUMMARY``), appended as a
markdown table. A suite without a report fails: the gate never passes a build it cannot see."""

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import yaml

from app.evals import recorded_marker
from harness.config import Settings, get_settings
from harness.evals import (
    AgentSummary,
    GateCheck,
    GateMode,
    GateVerdict,
    ReleaseGates,
    Summary,
    gate_agents,
    gate_golden,
    gate_markdown,
    load_gates,
    missing_report,
)

DEFAULT_GATES = Path("evals/gates.yaml")
GOLDEN, AGENTS = "golden set", "agents"


def set_name(path: Path) -> str:
    """A set's name as its reports are named: the ``name`` in the file, else the file's stem."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError, yaml.YAMLError:
        return path.stem
    name = raw.get("name") if isinstance(raw, dict) else None
    return str(name) if name else path.stem


def newest_report(directory: Path, name: str, mode: GateMode) -> Path | None:
    found = sorted(directory.glob(f"{name}-{mode}-*.json"))
    return found[-1] if found else None


def _summary(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    summary: dict[str, Any] = data["summary"]
    return summary


def _recorded_correct(golden_set: Path) -> int | None:
    marker = recorded_marker(golden_set)
    if not marker.exists():
        return None
    return int(json.loads(marker.read_text(encoding="utf-8"))["correct"])


def check_release(
    gates: ReleaseGates,
    mode: GateMode,
    *,
    golden_report: Path | None,
    agent_report: Path | None,
    recorded_correct: int | None,
) -> GateVerdict:
    """The verdict on one run's reports; a suite the gates file has no block for is not
    checked, a suite it has a block for and no report fails."""
    checks: list[GateCheck] = []
    golden_gate = gates.golden.get(mode)
    if golden_gate is not None:
        if golden_report is None:
            checks.append(missing_report(GOLDEN))
        else:
            summary = Summary.model_validate(_summary(golden_report))
            checks += gate_golden(GOLDEN, summary, golden_gate, recorded_correct=recorded_correct)
    agent_gate = gates.agents.get(mode)
    if agent_gate is not None:
        if agent_report is None:
            checks.append(missing_report(AGENTS))
        else:
            checks += gate_agents(
                AGENTS, AgentSummary.model_validate(_summary(agent_report)), agent_gate
            )
    return GateVerdict(mode=mode, checks=tuple(checks))


def run_gate(
    settings: Settings, gates_file: Path, mode: GateMode, reports: Path
) -> tuple[GateVerdict, tuple[Path, ...]]:
    golden_set = Path(settings.evals.golden_set)
    golden = newest_report(reports, set_name(golden_set), mode)
    agents = newest_report(reports, set_name(Path(settings.evals.agent_set)), mode)
    verdict = check_release(
        load_gates(gates_file),
        mode,
        golden_report=golden,
        agent_report=agents,
        recorded_correct=_recorded_correct(golden_set) if mode == "replay" else None,
    )
    return verdict, tuple(p for p in (golden, agents) if p is not None)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.release_gate", description=(__doc__ or "").split("\n")[0]
    )
    parser.add_argument("--mode", choices=["replay", "live"], default="replay")
    parser.add_argument("--reports", type=Path, help="report directory (default EVAL_REPORT_DIR)")
    parser.add_argument("--gates", type=Path, default=DEFAULT_GATES)
    parser.add_argument("--summary", type=Path, help="append the verdict as markdown here")
    args = parser.parse_args(argv)
    settings = get_settings()
    mode: GateMode = args.mode
    verdict, used = run_gate(
        settings, args.gates, mode, args.reports or Path(settings.evals.report_dir)
    )
    text = gate_markdown(verdict, used)
    print(text, end="")
    if args.summary:
        with args.summary.open("a", encoding="utf-8") as out:
            out.write(text)
    if not verdict.passed:
        print(
            "Release gate failed: "
            + "; ".join(
                f"{c.suite} {c.name} {c.actual} (limit {c.limit})" for c in verdict.failures
            )
        )
        if mode == "replay":
            print(
                "A replay miss means the prompts changed since the recording: when the change is "
                "intended, run `make eval-record` (and `make agent-eval-record`) and commit the "
                "new recordings with it."
            )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
