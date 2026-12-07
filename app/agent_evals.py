"""Run the agents' golden cases (P9.8): ``python -m app.agent_evals`` (``make agent-eval``,
``make agent-eval-replay``, ``make agent-eval-record``).

    python -m app.agent_evals --llm replay            # the recordings, free (T4)
    python -m app.agent_evals --llm live --sample 3   # the real model, cost-capped (T5)
    python -m app.agent_evals --llm record            # the real model, one recording per case
    python -m app.agent_evals --case ag-001 --case ag-005

Each case runs as the app runs it, acting for a person with the case's roles: an Analyst case
is a question asked in chat (the router must send it to L3), a Growth Advisor case a request
for advice, a Metadata Steward case a run over the source's leftovers. The eval's
conversations and caches stay in this process (``app.evals.eval_container``), and the caches
are emptied before every case so a case never depends on which ran before it. Reports go to
``EVAL_REPORT_DIR``; recordings to ``EVAL_AGENT_RECORDINGS``."""

import argparse
import asyncio
import logging
import sys
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from app.container import Container
from app.evals import close_after_eval, eval_container, open_for_eval
from harness.agents import (
    advice_or_note,
    check_advice,
    growth_task,
    report_or_note,
    steward_check,
    steward_task,
)
from harness.config import Settings, get_settings
from harness.core import Clock, LlmClient, Principal, PrincipalKind, StoreBundle, VectorStore
from harness.evals import (
    AgentAnswer,
    AgentBudget,
    AgentCase,
    AgentEvalRun,
    AgentEvalRunner,
    AgentMode,
    AgentName,
    AgentSet,
    AgentSummary,
    Ask,
    SwitchingLlm,
    load_agent_set,
    summarise_agent_run,
    write_agent_report,
)
from harness.observability import UsageCostRecorder
from harness.query import (
    AnswerEvent,
    DoneEvent,
    InvestigationEvent,
    InvestigationUpdate,
    LaneEvent,
    Outcome,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AgentEvalOutcome:
    run: AgentEvalRun
    summary: AgentSummary
    report_json: Path
    report_md: Path


def budgets(settings: Settings) -> dict[AgentName, AgentBudget]:
    """Each agent's budget per run, as the app gives it (AGENT_*)."""
    a = settings.agent
    return {
        "analyst": AgentBudget(
            max_steps=a.analyst_max_steps,
            max_input_tokens=a.analyst_max_input_tokens,
            max_output_tokens=a.analyst_max_output_tokens,
        ),
        "growth_advisor": AgentBudget(
            max_steps=a.advisor_max_steps,
            max_input_tokens=a.advisor_max_input_tokens,
            max_output_tokens=a.advisor_max_output_tokens,
        ),
        "metadata_steward": AgentBudget(
            max_steps=a.steward_max_steps,
            max_input_tokens=a.steward_max_input_tokens,
            max_output_tokens=a.steward_max_output_tokens,
        ),
    }


def asker(settings: Settings, source_id: str, case: AgentCase) -> Principal:
    """The person a case's agent works for: the case's roles, the source's database role."""
    return Principal(
        subject_id="eval-runner",
        kind=PrincipalKind.USER,
        display_name="Agent eval runner",
        roles=frozenset(case.roles),
        db_role=settings.sources[source_id].role,
    )


async def _investigated(
    updates: AsyncIterator[InvestigationUpdate],
    *,
    max_proposals: int | None = None,
    advice: bool = False,
) -> AgentAnswer:
    last: InvestigationUpdate | None = None
    async for update in updates:
        last = update
    if last is None or last.kind != "finished":
        return AgentAnswer(
            status="failed",
            task_id=last.task_id if last else None,
            problem=last.text if last else "no answer",
        )
    items: int | None = None
    problem: str | None = None
    if advice:
        items = len(advice_or_note(last.text).suggestions)
        problem = None if last.partial else check_advice(last.text)
    elif max_proposals is not None:
        items = len(report_or_note(last.text, max_proposals=max_proposals).proposals)
        problem = None if last.partial else steward_check(max_proposals)(last.text)
    return AgentAnswer(
        status="partial" if last.partial else "answered",
        task_id=last.task_id,
        steps=last.steps,
        tools=last.tools,
        failed_tools=last.failed_tools,
        stopped=last.stopped,
        answer=last.text,
        input_tokens=last.input_tokens,
        output_tokens=last.output_tokens,
        items=items,
        problem=problem,
    )


def case_asker(container: Container, source_id: str) -> Ask:
    settings = container.settings

    async def ask(case: AgentCase) -> AgentAnswer:
        await container.cache.delete_prefix("")  # every case starts from empty caches
        me = asker(settings, source_id, case)
        session = f"eval-{case.id}-{uuid4()}"
        if case.agent == "growth_advisor":
            task = growth_task(case.domain, case.task)
            return await _investigated(
                container.growth_advisor.investigate(task, me, session), advice=True
            )
        if case.agent == "metadata_steward":
            limit = settings.agent.steward_max_proposals
            task = steward_task(source_id, case.kind, case.task, max_proposals=limit)
            return await _investigated(
                container.metadata_steward.investigate(task, me, session), max_proposals=limit
            )
        return await _asked_in_chat(container, me, case.task)

    return ask


async def _asked_in_chat(container: Container, me: Principal, question: str) -> AgentAnswer:
    """The Analyst as users reach it: a question in chat, routed to L3."""
    pipeline = container.ask
    state = await pipeline.session(me, None)
    events = [e async for e in pipeline.ask(question, state, me, max_age_s=0)]
    lane = next((e.route.value for e in events if isinstance(e, LaneEvent)), None)
    done = events[-1]
    found = next((e for e in events if isinstance(e, InvestigationEvent)), None)
    answer = next((e.answer for e in events if isinstance(e, AnswerEvent)), None)
    if found is None or not isinstance(done, DoneEvent) or done.outcome is not Outcome.ANSWERED:
        outcome = done.outcome.value if isinstance(done, DoneEvent) else "no outcome"
        return AgentAnswer(status="failed", lane=lane, problem=f"the turn ended {outcome}")
    text = ""
    if answer is not None:
        text = "\n\n".join([answer.headline, *(s.body for s in answer.sections)])
    return AgentAnswer(
        status="partial" if found.partial else "answered",
        task_id=found.task_id,
        lane=lane,
        steps=found.steps,
        tools=found.tools,
        failed_tools=found.failed_tools,
        stopped=found.stopped,
        answer=text,
        input_tokens=found.input_tokens,
        output_tokens=found.output_tokens,
    )


def _settings_for(settings: Settings, mode: AgentMode) -> Settings:
    """Replay never calls a model (``fake``, unscripted: a call that reaches it is a bug);
    record and live use the real one, without cassettes. L3 is on: it is what's measured."""
    return settings.model_copy(
        update={
            "llm": settings.llm.model_copy(update={"mode": "fake" if mode == "replay" else "live"}),
            "agent": settings.agent.model_copy(update={"l3_enabled": True}),
        }
    )


async def run_agent_eval(
    settings: Settings,
    cases: AgentSet,
    mode: AgentMode,
    *,
    report_dir: Path,
    recordings: Path,
    llm: LlmClient | None = None,
    stores: StoreBundle | None = None,
    vectors: VectorStore | None = None,
) -> AgentEvalOutcome:
    """The agents' cases through a container built from ``settings``, as the app runs them;
    ``llm`` stands in for the real model (tests)."""
    switch: list[SwitchingLlm] = []

    def wrap(inner: LlmClient, _usage: UsageCostRecorder, _clock: Clock) -> LlmClient:
        switch.append(SwitchingLlm(inner))
        return switch[0]

    container, shared_cache = eval_container(
        _settings_for(settings, mode),
        cases.today,
        cases.timezone,
        llm=llm,
        stores=stores,
        vectors=vectors,
        llm_fake_responses={} if llm is None and mode == "replay" else None,
        llm_wrap=wrap,
    )
    (llm_switch,) = switch
    live = llm_switch.current
    try:
        await open_for_eval(container, shared_cache)
        await container.sync_skills()  # the agents read their skills from the registry
        await container.refresh_skills()
        await container.task_board.start()  # investigators follow their tasks on the board
        catalog = container.stores.catalog

        async def snapshot() -> object:
            return [
                (a.artifact_id, a.version, a.status, a.content_hash)
                for a in await catalog.list_artifacts(cases.source_id)
            ]

        runner = AgentEvalRunner(
            case_asker(container, cases.source_id),
            llm_switch,
            live,
            container.usage,
            container.clock,
            budgets=budgets(settings),
            recordings=recordings,
            snapshot=snapshot,
            max_cost=settings.evals.max_cost,
        )
        run = await runner.run(cases, mode, progress=lambda r: log.info("%s", r))
    finally:
        await container.task_board.stop()
        await close_after_eval(container)
    summary = summarise_agent_run(run)
    report_json, report_md = write_agent_report(run, summary, report_dir)
    return AgentEvalOutcome(run, summary, report_json, report_md)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.agent_evals", description=(__doc__ or "").split("\n")[0]
    )
    parser.add_argument("--set", type=Path, help="agent golden set (default EVAL_AGENT_SET)")
    parser.add_argument("--llm", choices=["replay", "record", "live"], default="replay")
    parser.add_argument("--sample", type=int, help="run this many cases, every agent first")
    parser.add_argument("--smoke", action="store_true", help="the quick sample (EVAL_AGENT_SAMPLE)")
    parser.add_argument("--case", action="append", default=[], help="only this case (repeatable)")
    parser.add_argument("--out", type=Path, help="report directory (default EVAL_REPORT_DIR)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    settings = get_settings()
    cases = load_agent_set(args.set or Path(settings.evals.agent_set))
    if args.case:
        cases = cases.only(args.case)
    cases = cases.sample(settings.evals.agent_sample if args.smoke else args.sample)
    mode: AgentMode = args.llm
    outcome = asyncio.run(
        run_agent_eval(
            settings,
            cases,
            mode,
            report_dir=args.out or Path(settings.evals.report_dir),
            recordings=Path(settings.evals.agent_recordings),
        )
    )
    s = outcome.summary
    rate = s.passed.rate
    cost = s.cost.cost_per_answer
    print(
        f"{cases.name} ({mode}): passed {rate * 100 if rate is not None else 0:.1f}% "
        f"({s.passed.correct}/{s.passed.total}), over budget {len(s.over_budget)}, "
        f"tokens per answer {s.cost.tokens_per_answer or 0:,.0f}, cost per answer "
        f"{cost if cost is not None else 'n/a'}" + (f", {s.skipped} skipped" if s.skipped else "")
    )
    print(f"report: {outcome.report_md}")
    return 0 if s.passed.total and s.passed.correct == s.passed.total and not s.over_budget else 1


if __name__ == "__main__":
    sys.exit(main())
