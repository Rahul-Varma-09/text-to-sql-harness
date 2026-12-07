"""Agent evals (P9.8) on fakes: the golden agent set, recordings that replay every model call of
a run (an agent's turns only where the run got where the recording did), the trajectory,
answer and budget checks, the runner's modes and its report."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from harness.core import (
    FakeClock,
    FakeLlmClient,
    LlmMessage,
    LlmRequest,
    LlmTier,
    Role,
)
from harness.evals import (
    AgentAnswer,
    AgentBudget,
    AgentCase,
    AgentEvalRunner,
    AgentName,
    AgentSet,
    AgentSetError,
    RecordedCall,
    Recording,
    RecordingClient,
    ReplayClient,
    SwitchingLlm,
    TrajectoryMismatchError,
    after_of,
    agent_markdown,
    check_run,
    load_agent_set,
    recording_path,
    summarise_agent_run,
    write_agent_report,
)
from harness.observability import UsageCostRecorder, load_prices

REPO = Path(__file__).resolve().parents[3]
CASES = REPO / "evals" / "golden" / "agents_v1.yaml"
RECORDINGS = REPO / "evals" / "golden" / "agents_v1.recorded"
PRICES = REPO / "config" / "llm_prices.toml"
NOW = datetime(2026, 12, 1, 12, tzinfo=UTC)
BUDGET = AgentBudget(max_steps=5, max_input_tokens=10_000, max_output_tokens=1_000)
BUDGETS: dict[AgentName, AgentBudget] = {
    "analyst": BUDGET,
    "growth_advisor": BUDGET,
    "metadata_steward": BUDGET,
}


def _request(purpose: str, last: str) -> LlmRequest:
    return LlmRequest(
        tier=LlmTier.FRONTIER,
        purpose=purpose,
        system="s",
        messages=(LlmMessage(role="user", content=last),),
        max_tokens=100,
    )


def _case(**changes: Any) -> AgentCase:
    data: dict[str, Any] = {
        "id": "ag-900",
        "agent": "analyst",
        "task": "Why did orders drop in April?",
        "roles": ["analyst"],
    }
    return AgentCase.model_validate({**data, **changes})


def _answer(**changes: Any) -> AgentAnswer:
    data: dict[str, Any] = {
        "status": "answered",
        "lane": "L3",
        "steps": 2,
        "tools": ("skills.load_skill", "query.ask", "insights.explain_change"),
        "answer": "Orders dropped in April.",
        "input_tokens": 500,
        "output_tokens": 50,
    }
    return AgentAnswer.model_validate({**data, **changes})


# ------------------------------------------------------------------ the golden agent set


def test_the_shipped_set_loads_with_every_agent_and_a_recording_each() -> None:
    cases = load_agent_set(CASES)
    assert {c.agent for c in cases.cases} == {"analyst", "growth_advisor", "metadata_steward"}
    assert all(c.expect.lane == "L3" for c in cases.cases if c.agent == "analyst")
    for case in cases.cases:
        recording = Recording.load(recording_path(RECORDINGS, case.id))
        assert (recording.case_id, recording.agent, recording.task) == (
            case.id,
            case.agent,
            case.task,
        )


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"domain": "sales"}, "only a Growth Advisor case has a domain"),
        ({"kind": "relationship"}, "only a Metadata Steward case has a kind"),
        ({"expect": {"min_items": 1}}, "min_items counts suggestions or proposals"),
        ({"roles": []}, "roles"),
        ({"id": "ag-1"}, "id"),
        ({"agent": "oracle"}, "agent"),
    ],
)
def test_malformed_cases_are_refused(changes: dict[str, Any], problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        _case(**changes)


def test_a_bad_set_file_says_what_is_wrong(tmp_path: Path) -> None:
    with pytest.raises(AgentSetError, match="no agent golden set"):
        load_agent_set(tmp_path / "missing.yaml")
    bad = tmp_path / "bad.yaml"
    case = {"id": "ag-001", "agent": "analyst", "task": "why", "roles": ["analyst"]}
    bad.write_text(
        json.dumps(
            {"name": "x", "source_id": "dw_ch", "today": "2026-12-01", "timezone": "UTC",
             "cases": [case, case]}
        )
    )  # fmt: skip
    with pytest.raises(AgentSetError, match="ag-001"):
        load_agent_set(bad)


def test_a_sample_takes_every_agent_first() -> None:
    cases = load_agent_set(CASES)
    three = cases.sample(3)
    assert {c.agent for c in three.cases} == {"analyst", "growth_advisor", "metadata_steward"}
    four = cases.sample(4)
    assert len(four.cases) == 4
    assert [c.id for c in four.cases] == sorted(c.id for c in four.cases)  # the set's order
    assert cases.sample(None) is cases
    assert [c.id for c in cases.only(["ag-002"]).cases] == ["ag-002"]
    with pytest.raises(AgentSetError, match="ag-999"):
        cases.only(["ag-999"])


# ------------------------------------------------------------------ recordings


def test_after_of_reads_what_a_turn_answers() -> None:
    assert after_of(_request("agent_analyst", "Your task: why")) is None
    assert after_of(_request("agent_analyst", "Result of query.ask: {...}")) == "query.ask"
    assert after_of(_request("agent_analyst", "You must stop now: ...")) == "<stop>"
    assert after_of(_request("agent_analyst", "That wasn't a usable action")) == "<retry>"


def _recording() -> Recording:
    def call(purpose: str, after: str | None, text: str) -> RecordedCall:
        return RecordedCall(
            purpose=purpose,
            after=after,
            text=text,
            model="claude-sonnet-5-5",
            input_tokens=1000,
            output_tokens=100,
        )

    return Recording(
        case_id="ag-900",
        agent="analyst",
        recorded="hand-written",
        task="why",
        calls=(
            call("router", None, "route L3"),
            call("agent_analyst", None, "turn 1"),
            call("router", None, "route L1"),
            call("agent_analyst", "query.ask", "turn 2"),
        ),
    )


async def test_replay_serves_each_purpose_in_order_and_reports_the_recorded_usage() -> None:
    usage = UsageCostRecorder(load_prices(PRICES))
    replay = ReplayClient(_recording(), usage, FakeClock(NOW))
    assert (await replay.complete(_request("router", "anything"))).text == "route L3"
    assert (await replay.complete(_request("agent_analyst", "Your task: why"))).text == "turn 1"
    assert (await replay.complete(_request("router", "anything"))).text == "route L1"
    turn = await replay.complete(_request("agent_analyst", "Result of query.ask: {}"))
    assert (turn.text, turn.model, turn.usage.input_tokens) == ("turn 2", "claude-sonnet-5-5", 1000)
    assert replay.unserved == 0
    assert replay.problems == []
    (total, *rest) = [t for t in usage.totals() if t.purpose == "agent_analyst"]
    assert not rest
    assert (total.source, total.calls, total.input_tokens) == ("replay", 2, 2000)
    assert total.billed_cost == 0
    assert total.list_cost > 0


async def test_a_run_that_goes_elsewhere_fails_the_replay() -> None:
    replay = ReplayClient(_recording(), UsageCostRecorder(load_prices(PRICES)), FakeClock(NOW))
    await replay.complete(_request("router", "anything"))
    await replay.complete(_request("agent_analyst", "Your task: why"))
    with pytest.raises(TrajectoryMismatchError, match=r"answers query\.ask, the run reached"):
        await replay.complete(_request("agent_analyst", "Result of semantic.search: {}"))
    with pytest.raises(TrajectoryMismatchError, match="unrecorded ir_generation"):
        await replay.complete(_request("ir_generation", "Question: x"))
    assert len(replay.problems) == 2
    assert replay.unserved == 2


async def test_recording_keeps_every_call_with_what_each_turn_answers() -> None:
    inner = FakeLlmClient({"agent_analyst": "turn", "router": "route"}, model="claude-haiku-5-5")
    recorder = RecordingClient(inner)
    await recorder.complete(_request("router", "Result of nothing"))
    await recorder.complete(_request("agent_analyst", "Result of query.ask: {}"))
    router, turn = recorder.calls
    assert (router.purpose, router.after) == ("router", None)  # only agent turns are matched
    assert (turn.after, turn.text, turn.model) == ("query.ask", "turn", "claude-haiku-5-5")
    assert turn.input_tokens > 0


# ------------------------------------------------------------------ the checks


def _failed(case: AgentCase, answer: AgentAnswer, unchanged: bool | None = None) -> set[str]:
    return {c.name for c in check_run(case, answer, BUDGET, unchanged=unchanged) if not c.ok}


def test_a_good_run_passes_every_check() -> None:
    case = _case(
        expect={
            "lane": "L3",
            "must_call": ["query.ask", "insights.explain_change"],
            "must_not_call": ["insights.send_digest"],
            "max_steps": 3,
            "mentions": ["april"],
        }
    )
    checks = check_run(case, _answer(), BUDGET, unchanged=None)
    assert all(c.ok for c in checks), checks
    assert {c.name for c in checks} == {
        "status", "lane", "must_call", "must_not_call", "tools_ok", "steps", "tokens", "mentions",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("expect", "answer", "failed"),
    [
        ({}, {"status": "failed", "problem": "crashed"}, {"status"}),
        ({}, {"status": "partial", "stopped": "used all 5 steps"}, {"status"}),
        ({"status": "any"}, {"status": "partial", "stopped": "x", "steps": 6}, set()),
        ({"lane": "L3"}, {"lane": "L2"}, {"lane"}),
        ({"must_call": ["insights.explain_change", "query.ask"]}, {}, {"must_call"}),
        ({"must_call": ["semantic.search"]}, {}, {"must_call"}),
        ({"must_not_call": ["query.ask"]}, {}, {"must_not_call"}),
        ({}, {"failed_tools": ("query.ask",)}, {"tools_ok"}),
        ({"tools_fail": 1}, {"failed_tools": ("query.ask",)}, set()),
        ({"max_steps": 1}, {}, {"steps"}),
        ({}, {"steps": 6}, {"steps"}),  # over the budget's 5 without a stop
        ({}, {"input_tokens": 10_001}, {"tokens"}),
        ({}, {"output_tokens": 1_001}, {"tokens"}),
        ({"mentions": ["September"]}, {}, {"mentions"}),
    ],
)
def test_each_check_fails_when_the_run_breaks_it(
    expect: dict[str, Any], answer: dict[str, Any], failed: set[str]
) -> None:
    assert _failed(_case(expect=expect), _answer(**answer)) == failed


def test_growth_and_steward_answers_must_hold_and_count() -> None:
    growth = _case(agent="growth_advisor", expect={"min_items": 1})
    assert _failed(growth, _answer(items=1)) == set()
    assert _failed(growth, _answer(items=0)) == {"min_items"}
    assert _failed(growth, _answer(items=1, problem="no sample")) == {"answer_holds"}
    steward = _case(agent="metadata_steward", expect={"changes_nothing": True})
    assert _failed(steward, _answer(), unchanged=True) == set()
    assert _failed(steward, _answer(), unchanged=False) == {"changes_nothing"}


# ------------------------------------------------------------------ the runner


class _Asks:
    """An entry point that calls the model the way an agent would: one turn per call."""

    def __init__(self, llm: SwitchingLlm, answer: AgentAnswer) -> None:
        self.llm, self.answer, self.cases = llm, answer, []  # type: ignore[var-annotated]

    async def __call__(self, case: AgentCase) -> AgentAnswer:
        self.cases.append(case.id)
        await self.llm.complete(_request("agent_analyst", "Your task: why"))
        return self.answer


def _set(*cases: AgentCase) -> AgentSet:
    return AgentSet(name="t", source_id="dw_ch", today=NOW.date(), timezone="UTC", cases=cases)


def _runner(
    tmp_path: Path, answer: AgentAnswer, max_cost: Decimal | None = None
) -> tuple[AgentEvalRunner, _Asks, UsageCostRecorder, list[object]]:
    usage = UsageCostRecorder(load_prices(PRICES))
    live = FakeLlmClient({"agent_analyst": "live turn"}, model="claude-sonnet-5-5")
    switch = SwitchingLlm(live)
    asks = _Asks(switch, answer)
    catalog: list[object] = [1]

    async def snapshot() -> object:
        return list(catalog)

    runner = AgentEvalRunner(
        asks,
        switch,
        live,
        usage,
        FakeClock(NOW),
        budgets=BUDGETS,
        recordings=tmp_path,
        snapshot=snapshot,
        max_cost=max_cost,
    )
    return runner, asks, usage, catalog


async def test_record_then_replay(tmp_path: Path) -> None:
    case = _case(expect={"must_call": ["query.ask"]})
    runner, asks, _usage, _ = _runner(tmp_path, _answer())
    unrecorded = await runner.run(_set(case), "replay")
    assert unrecorded.cases[0].skipped
    assert "not recorded" in unrecorded.cases[0].reason
    assert asks.cases == []
    recorded = await runner.run(_set(case), "record")
    assert recorded.cases[0].passed
    saved = Recording.load(recording_path(tmp_path, case.id))
    assert [(c.purpose, c.after, c.text) for c in saved.calls] == [
        ("agent_analyst", None, "live turn")
    ]
    assert saved.recorded == "live 2026-12-01"
    replayed = await runner.run(_set(case), "replay")
    (result,) = replayed.cases
    assert result.passed, result.reason
    assert result.recorded == "live 2026-12-01"
    assert (result.llm_calls, result.billed) == (1, Decimal(0))
    assert result.cost > 0  # list price of the recorded call
    changed = case.model_copy(update={"task": "Why did revenue fall?"})
    stale = await runner.run(_set(changed), "replay")
    assert "changed since it was recorded" in stale.cases[0].reason


async def test_a_replay_that_leaves_calls_unasked_fails(tmp_path: Path) -> None:
    case = _case()
    Recording(
        case_id=case.id,
        agent="analyst",
        recorded="hand-written",
        task=case.task,
        calls=(
            RecordedCall(purpose="agent_analyst", text="1", model="m"),
            RecordedCall(purpose="agent_analyst", after="query.ask", text="2", model="m"),
        ),
    ).save(recording_path(tmp_path, case.id))
    runner, _asks, _usage, _ = _runner(tmp_path, _answer())
    (result,) = (await runner.run(_set(case), "replay")).cases
    assert not result.passed
    assert "replay: 1 recorded calls never asked for" in result.reason


async def test_a_case_that_changes_the_catalog_fails(tmp_path: Path) -> None:
    case = _case(agent="metadata_steward", expect={"changes_nothing": True})
    runner, asks, _usage, catalog = _runner(tmp_path, _answer())

    async def writes(c: AgentCase) -> AgentAnswer:
        catalog.append(2)
        return await _Asks.__call__(asks, c)

    runner._ask = writes
    (result,) = (await runner.run(_set(case), "live")).cases
    assert not result.passed
    assert "changes_nothing" in result.reason


async def test_a_crash_fails_the_case_not_the_run(tmp_path: Path) -> None:
    runner, _asks, _usage, _ = _runner(tmp_path, _answer())

    async def boom(_: AgentCase) -> AgentAnswer:
        raise RuntimeError("tool exploded")

    runner._ask = boom
    run = await runner.run(_set(_case(), _case(id="ag-901")), "live")
    assert [c.status for c in run.cases] == ["failed", "failed"]
    assert "crashed: RuntimeError: tool exploded" in run.cases[0].reason


async def test_live_runs_stop_at_the_cost_cap(tmp_path: Path) -> None:
    runner, asks, _usage, _ = _runner(tmp_path, _answer(), max_cost=Decimal("0.000001"))
    run = await runner.run(_set(_case(), _case(id="ag-901")), "live")
    # the fake model isn't billed, so nothing is spent: both run
    assert asks.cases == ["ag-900", "ag-901"]
    assert not run.stopped_for_budget
    usage = UsageCostRecorder(load_prices(PRICES))
    billed = AgentEvalRunner(
        asks, SwitchingLlm(asks.llm.current), asks.llm.current, usage, FakeClock(NOW),
        budgets=BUDGETS, recordings=tmp_path, snapshot=lambda: _none(),
        max_cost=Decimal("0.000001"),
    )  # fmt: skip

    async def pays(case: AgentCase) -> AgentAnswer:
        from harness.core import UsageRecord

        usage.record(
            UsageRecord(
                purpose="agent_analyst", tier=LlmTier.FRONTIER, model="claude-sonnet-5-5",
                source="live", input_tokens=1000, output_tokens=100, cache_read_tokens=0,
                cache_write_tokens=0, latency_ms=1, stop_reason="end_turn", recorded_at=NOW,
            )
        )  # fmt: skip
        return _answer()

    billed._ask = pays
    capped = await billed.run(_set(_case(), _case(id="ag-901")), "live")
    assert [c.skipped for c in capped.cases] == [False, True]
    assert capped.stopped_for_budget


async def _none() -> object:
    return None


# ------------------------------------------------------------------ the report


async def test_the_report_counts_passes_budgets_and_cost(tmp_path: Path) -> None:
    runner, _asks, _usage, _ = _runner(tmp_path, _answer())
    await runner.run(_set(_case()), "record")
    over = _answer(steps=9)
    runner2, _a, _u, _c = _runner(tmp_path, over)
    good = await runner.run(_set(_case()), "replay")
    bad = await runner2.run(_set(_case()), "replay")
    run = good.model_copy(update={"cases": good.cases + bad.cases})
    summary = summarise_agent_run(run)
    assert (summary.ran, summary.passed.correct) == (2, 1)
    assert summary.over_budget == ("ag-900",)
    assert summary.by_agent["analyst"].total == 2
    assert summary.by_check["steps"].correct == 1
    assert summary.cost.cost_per_answer is not None
    assert summary.cost.cost_per_answer > 0
    text = agent_markdown(run, summary)
    assert "| Over budget | 1 (ag-900) |" in text
    assert "| analyst | 50.0% (1/2)" in text
    json_path, md_path = write_agent_report(run, summary, tmp_path / "reports")
    assert json.loads(json_path.read_text())["summary"]["passed"]["correct"] == 1
    assert md_path.read_text() == text


def test_hand_written_recordings_are_flagged_in_the_report() -> None:
    case = _case()
    result = {"id": case.id, "agent": "analyst", "task": case.task, "tags": (), "passed": True,
              "recorded": "hand-written", "status": "answered"}  # fmt: skip
    from harness.evals import AgentEvalRun

    run = AgentEvalRun.model_validate(
        {"set_name": "t", "mode": "replay", "started_at": NOW, "finished_at": NOW,
         "cases": [result]}
    )  # fmt: skip
    assert "1 recordings are hand-written (ag-900)" in agent_markdown(run, summarise_agent_run(run))


def test_roles_come_from_the_case() -> None:
    assert _case(roles=["data_steward"]).roles == (Role.DATA_STEWARD,)
