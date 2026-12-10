"""Run a golden set (P3.12): ``python -m app.evals`` (``make eval``, ``make eval-smoke``,
``make eval-oracle``, ``make eval-record``).

    python -m app.evals --llm oracle            # the pipeline and the reference queries, no model
    python -m app.evals --llm live --sample 30  # the real model, 30 cases, cost-capped
    python -m app.evals --llm record            # the real model, saving its answers for replay
    python -m app.evals --llm replay            # those saved answers again, for free
    python -m app.evals --llm replay --save-skill-scores  # and keep them in the registry

Every report scores the skill versions the run used (``By skill version``): a version on the
cases that called it. ``--save-skill-scores`` keeps them in this environment's skills
registry, where promotion compares them with the active version's; ``python -m
app.skill_scores <report.json>`` keeps a report's scores in another environment's registry.
Only a whole run on the model counts (not the oracle, a sample or a run cut short).

Settings come from the environment (``ENV_FILE``, e.g. ``.env.integration`` for the stack's
ClickHouse and Cube). The planner's clock is set to the golden set's ``today``, so relative
periods resolve the same on every run. Reference queries run on the source as its own role,
with ``join_use_nulls = 1`` (as Cube's ClickHouse driver does), so missing related records are
NULL, not empty strings. Reports go to ``EVAL_REPORT_DIR``; a record run also writes
``<set>.recorded.json`` next to the set, naming the models, so replay knows its answers exist."""

import argparse
import asyncio
import dataclasses
import json
import logging
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Final

from app.container import COMPOSE_SKILL, DELTA_SKILL, IR_SKILL, Container, build_container
from harness.config import Settings, get_settings
from harness.core import (
    Clock,
    CompiledQuery,
    FakeClock,
    InMemoryCacheStore,
    InMemoryEventStore,
    LlmClient,
    Principal,
    PrincipalKind,
    Responder,
    Role,
    StoreBundle,
    VectorStore,
)
from harness.evals import (
    EvalRun,
    EvalRunner,
    GoldenSet,
    Mode,
    Summary,
    load_baseline,
    load_golden_set,
    oracle_responders,
    record_skill_scores,
    score_skills,
    summarise_run,
    unscorable,
    write_report,
)
from harness.knowledge import release
from harness.memory import SessionMemory
from harness.observability import UsageCostRecorder
from harness.query import (
    ANSWER_COMPOSITION_PURPOSE,
    IR_DELTA_PURPOSE,
    IR_GENERATION_PURPOSE,
    Planner,
    ResultCache,
    SemanticCache,
)
from harness.skills import Skill

log = logging.getLogger(__name__)

REFERENCE_SETTINGS = "SETTINGS join_use_nulls = 1"

SCORED_STAGES: Final = {
    IR_GENERATION_PURPOSE: IR_SKILL,
    IR_DELTA_PURPOSE: DELTA_SKILL,
    ANSWER_COMPOSITION_PURPOSE: COMPOSE_SKILL,
}
"""The pipeline stages a golden set measures, and the skill each follows."""


@dataclass(frozen=True)
class EvalOutcome:
    run: EvalRun
    summary: Summary
    report_json: Path
    report_md: Path


def recorded_marker(golden_path: Path) -> Path:
    return golden_path.with_name(f"{golden_path.stem}.recorded.json")


def service_principal(settings: Settings, source_id: str) -> Principal:
    return Principal(
        subject_id="eval-runner",
        kind=PrincipalKind.SERVICE,
        display_name="Eval runner",
        roles=frozenset({Role.VIEWER}),
        db_role=settings.sources[source_id].role,
    )


def _settings_for(settings: Settings, mode: Mode) -> Settings:
    """The LLM mode a run needs: the oracle is the fake model, scripted and metered. The golden
    set measures the semantic lanes (L0, L1), so L2 and L3 are off: their questions expect "not
    available" here. The Analyst is evaluated on its own trajectories (P9.8); L2 gets its
    per-engine section of the golden set with Phase 5's exit gate."""
    llm_mode = "fake" if mode == "oracle" else mode
    return settings.model_copy(
        update={
            "llm": settings.llm.model_copy(update={"mode": llm_mode}),
            "agent": settings.agent.model_copy(update={"l3_enabled": False}),
            "query": settings.query.model_copy(update={"l2_enabled": False}),
        }
    )


def eval_container(
    settings: Settings,
    today: date,
    timezone: str,
    *,
    llm: LlmClient | None = None,
    stores: StoreBundle | None = None,
    vectors: VectorStore | None = None,
    llm_fake_responses: Mapping[str, Responder] | None = None,
    llm_wrap: Callable[[LlmClient, UsageCostRecorder, Clock], LlmClient] | None = None,
) -> tuple[Container, object]:
    """A container for an eval run, as the app builds it, except: the planner's "today" is
    fixed (tokens, memory and caches keep real time: Cube refuses a token that expired by the
    wall clock), and the run writes nothing the app shares: its conversations and both caches
    stay in this process (a shared cache must never serve the oracle's scripted answers).
    Returns the container and the configured cache it replaced (``open_for_eval`` closes it)."""
    built = build_container(
        settings,
        llm=llm,
        stores=stores,
        vectors=vectors,
        llm_fake_responses=llm_fake_responses,
        llm_wrap=llm_wrap,
    )
    fixed = FakeClock(datetime.combine(today, time(12), tzinfo=UTC))
    isolated = InMemoryCacheStore(built.clock)
    container = dataclasses.replace(
        built,
        planner=Planner(
            {sid: source.adapter for sid, source in settings.sources.items()},
            fixed,
            max_rows=settings.query.max_rows,
            timezone=timezone,
        ),
        memory=SessionMemory(InMemoryEventStore(), built.clock),
        cache=isolated,
        result_cache=ResultCache(isolated, built.clock, ttl_s=settings.cache.ttl_s),
        semantic_cache=SemanticCache(
            isolated, built.clock, ttl_s=settings.cache.ttl_s, answer_style="eval"
        ),
    )
    return container, built.cache


async def open_for_eval(container: Container, shared_cache: object) -> None:
    """Open the stores and get retrieval ready: scoring against empty or stale indexes would
    measure a pipeline no user gets, so a failure here stops the run."""
    await release(shared_cache)  # the configured (maybe shared) cache is never used
    await container.stores.open()
    await container.regenerate_cube_model()
    await container.cards.refresh_all()
    await container.warm_compiler()


async def close_after_eval(container: Container) -> None:
    await container.close_stores()
    await release(container.compiler)
    await container.source_pool.close()
    await release(container.cache)


async def run_eval(
    settings: Settings,
    golden: GoldenSet,
    mode: Mode,
    *,
    report_dir: Path,
    llm: LlmClient | None = None,
    stores: StoreBundle | None = None,
    vectors: VectorStore | None = None,
    sampled: bool = False,
    save_skill_scores: bool = False,
) -> EvalOutcome:
    """The golden set through a container built from ``settings``, as the app runs."""
    fakes = oracle_responders(golden) if mode == "oracle" and llm is None else None
    container, shared_cache = eval_container(
        _settings_for(settings, mode),
        golden.today,
        golden.timezone,
        llm=llm,
        stores=stores,
        vectors=vectors,
        llm_fake_responses=fakes,
    )
    try:
        await open_for_eval(container, shared_cache)
        run = await _run(container, golden, mode)
        run = run.model_copy(
            update={
                "sampled": sampled,
                "skills": score_skills(run.cases, _skills_by_stage(container)),
            }
        )
        if save_skill_scores:
            await _save_skill_scores(container, run)
    finally:
        await close_after_eval(container)
    summary = summarise_run(run)
    baseline_file = settings.evals.baseline_file
    baseline = load_baseline(Path(baseline_file) if baseline_file else None)
    report_json, report_md = write_report(run, summary, baseline, report_dir)
    return EvalOutcome(run, summary, report_json, report_md)


def _skills_by_stage(container: Container) -> dict[str, Skill]:
    """The skill version each scored pipeline stage followed in this run."""
    slots = container.skill_slots
    return {stage: slots[name].current for stage, name in SCORED_STAGES.items() if name in slots}


async def _save_skill_scores(container: Container, run: EvalRun) -> None:
    why = unscorable(
        run.mode,
        sampled=run.sampled,
        skipped=sum(c.skipped for c in run.cases),
        stopped=run.stopped_for_budget or run.stopped_unreachable,
    )
    if why is not None:
        print(f"skill scores not saved: {why}")
        return
    name = f"{run.set_name}-{run.mode}-{run.started_at:%Y%m%dT%H%M%SZ}"
    for line in await record_skill_scores(container.skills_registry, run.skills, run=name):
        print(f"skill score saved: {line}")


async def _run(container: Container, golden: GoldenSet, mode: Mode) -> EvalRun:
    settings = container.settings
    principal = service_principal(settings, golden.source_id)
    source = container.source_pool.get(golden.source_id)
    engine = settings.sources[golden.source_id].adapter

    async def reference(sql: str) -> Sequence[Sequence[object]]:
        statement = f"{sql.strip()} {REFERENCE_SETTINGS}" if engine == "clickhouse" else sql
        result = await source.execute(
            CompiledQuery(engine=engine, statement=statement),
            principal,
            max_rows=settings.query.max_rows,
            timeout_s=settings.cube.timeout_s,
        )
        return result.rows

    def progress(case: object) -> None:
        log.info("%s", case)

    runner = EvalRunner(
        lambda: container.ask,
        container.usage,
        reference,
        principal,
        container.clock,
        max_cost=settings.evals.max_cost,
    )
    return await runner.run(golden, mode, progress=progress)


def _write_marker(golden_path: Path, settings: Settings, outcome: EvalOutcome) -> None:
    marker = {
        "set": outcome.run.set_name,
        "recorded_at": outcome.run.finished_at.isoformat(),
        "small_model": settings.llm.small_model,
        "frontier_model": settings.llm.frontier_model,
        "cases": outcome.summary.ran,
        "correct": outcome.summary.accuracy.correct,
        "case_ids": [c.id for c in outcome.run.cases if not c.skipped],
    }
    recorded_marker(golden_path).write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.evals", description=__doc__.split("\n")[0])
    parser.add_argument("--set", type=Path, help="golden set file (default EVAL_GOLDEN_SET)")
    parser.add_argument("--llm", choices=["oracle", "replay", "record", "live"], default="oracle")
    parser.add_argument("--sample", type=int, help="run this many cases, spread across the set")
    parser.add_argument(
        "--smoke", action="store_true", help="run the quick sample (EVAL_SAMPLE cases)"
    )
    parser.add_argument("--out", type=Path, help="report directory (default EVAL_REPORT_DIR)")
    parser.add_argument(
        "--min-accuracy", type=float, help="exit 1 when accuracy is below this (0 to 1)"
    )
    parser.add_argument(
        "--save-skill-scores",
        action="store_true",
        help="keep the skill versions' scores in this environment's skills registry",
    )
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    path = args.set or Path(settings.evals.golden_set)
    full = load_golden_set(path)
    golden = full.sample(settings.evals.sample if args.smoke else args.sample)
    mode: Mode = args.llm
    outcome = asyncio.run(
        run_eval(
            settings,
            golden,
            mode,
            report_dir=args.out or Path(settings.evals.report_dir),
            sampled=len(golden.cases) < len(full.cases),
            save_skill_scores=args.save_skill_scores,
        )
    )
    if outcome.run.stopped_unreachable:
        print(
            f"{golden.name} ({mode}): stopped, the model stopped answering (connection or API "
            f"errors); nothing was recorded as a result. Check the network and run it again. "
            f"report: {outcome.report_md}"
        )
        return 2
    if mode == "record":
        _write_marker(path, settings, outcome)
    s = outcome.summary
    rate = s.accuracy.rate
    print(
        f"{golden.name} ({mode}): accuracy {rate * 100 if rate is not None else 0:.1f}% "
        f"({s.accuracy.correct}/{s.accuracy.total}), tokens per answer "
        f"{s.tokens_per_answer or 0:,.0f}, cost {s.cost_total:.4f}"
        + (f", {s.skipped} skipped at the cost cap" if s.skipped else "")
    )
    print(f"report: {outcome.report_md}")
    if args.min_accuracy is not None and (rate or 0) < args.min_accuracy:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
