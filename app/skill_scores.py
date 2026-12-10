"""Keep an eval report's skill scores in a skills registry: ``python -m app.skill_scores
<report.json>`` (``make skill-scores REPORT=...``).

A golden-set run scores every skill version it used (``app.evals``; the report's ``By skill
version``). Promotion (Admin > Skills) compares a candidate's scores with the active
version's, so a version needs them before it is promoted without forcing. ``--save-skill-scores``
on the run keeps them in the run's own environment; this keeps a report's scores in the
registry of the environment ``ENV_FILE`` names (by default ``.env``: the dev app's), e.g.
from a run on the integration stack. A version is scored only when that registry holds the
same content the run used, and only from a whole run on the model."""

import argparse
import asyncio
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from app.stores import build_stores
from harness.config import get_settings
from harness.core import HarnessError, SystemClock
from harness.evals import EvalRun, record_skill_scores, unscorable
from harness.skills import SkillError, SkillRegistry


def load_run(report: Path) -> EvalRun:
    data = json.loads(report.read_text(encoding="utf-8"))
    return EvalRun.model_validate(data["run"])


async def save(report: Path) -> list[str]:
    run = load_run(report)
    why = unscorable(
        run.mode,
        sampled=run.sampled,
        skipped=sum(c.skipped for c in run.cases),
        stopped=run.stopped_for_budget or run.stopped_unreachable,
    )
    if why is not None:
        raise ValueError(f"{report.name}: its skill scores can't be kept: {why}")
    if not run.skills:
        raise ValueError(f"{report.name} scores no skill versions (a report from before they were)")
    settings = get_settings()
    stores = build_stores(settings)
    await stores.open()
    try:
        registry = SkillRegistry(
            stores.skills,
            stores.audit,
            SystemClock(),
            promote_metric=settings.skills.promote_metric,
            promote_tolerance=settings.skills.promote_tolerance,
        )
        return await record_skill_scores(registry, run.skills, run=report.stem)
    finally:
        await stores.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.skill_scores", description=__doc__.split("\n")[0]
    )
    parser.add_argument("report", type=Path, help="an eval report (.json) from app.evals")
    args = parser.parse_args(argv)
    try:
        lines = asyncio.run(save(args.report))
    except (ValueError, HarnessError, SkillError) as exc:
        print(f"not saved: {exc}")
        return 1
    for line in lines:
        print(f"saved: {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
