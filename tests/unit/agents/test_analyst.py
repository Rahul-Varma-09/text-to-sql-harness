"""The Analyst (P9.4) on the L3 lane, from replayed trajectories: a "why" question in chat
becomes an Analyst task on the governed path; the recorded turns replay in order, so the tool
order, the budget and the final answer are checked against what was recorded."""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from harness.agents import ANALYST_KIND, ANALYST_TOOLS, agent_principal, analyst_profile
from harness.config import Settings
from harness.core import Budget, PrincipalKind, Role, TaskEnvelope
from harness.observability import Telemetry
from testkit.asklab import ASHA, RAVI, Lab
from testkit.trajectories import STOP, Trajectory, TrajectoryReplay, trajectories

RECORDED = trajectories(ANALYST_KIND)


def _ask(client: TestClient, lab: Lab, question: str) -> list[dict[str, Any]]:
    api = lab.container.settings.api
    url = f"{api.base_path}/{api.version}{lab.container.settings.routes.ask}"
    response = client.post(url, json={"question": question}, headers=lab.headers())
    assert response.status_code == 200, response.text
    return [
        json.loads(frame.split("\n", 1)[1].removeprefix("data: "))
        for frame in response.text.strip().split("\n\n")
    ]


@pytest.fixture
def replay(
    request: pytest.FixtureRequest, settings: Settings, telemetry: Telemetry
) -> Iterator[tuple[Lab, TrajectoryReplay, TestClient]]:
    trajectory: Trajectory = request.param
    agent = settings.agent.model_copy(update=trajectory.settings)
    lab = Lab(settings.model_copy(update={"agent": agent}), telemetry)
    replayer = TrajectoryReplay(trajectory)
    lab.llm._responses[trajectory.purpose] = replayer
    with TestClient(create_app(container=lab.container)) as client:
        yield lab, replayer, client


@pytest.mark.parametrize("replay", list(RECORDED.values()), ids=list(RECORDED), indirect=True)
def test_replayed_trajectories(replay: tuple[Lab, TrajectoryReplay, TestClient]) -> None:
    lab, replayer, client = replay
    trajectory = replayer.trajectory
    events = _ask(client, lab, trajectory.question)
    kinds = [e["type"] for e in events]
    assert replayer.remaining == 0, kinds  # every recorded turn was asked for, in order
    lane = next(e for e in events if e["type"] == "lane")
    assert lane["route"] == "L3"
    done = events[-1]
    assert done["outcome"] == "answered", done
    # the tool order, through the real gateway
    (investigation,) = [e for e in events if e["type"] == "investigation"]
    expect = trajectory.expect
    assert tuple(investigation["tools"]) == expect.tools
    assert (investigation["partial"], investigation["stopped"]) == (expect.partial, expect.stopped)
    # the budget: never more turns than allowed (plus the one wrap-up after a stop)
    max_steps = lab.container.settings.agent.analyst_max_steps
    wrap_up = any(t.after == STOP for t in trajectory.turns)
    assert investigation["steps"] <= max_steps + wrap_up
    assert len(replayer.requests) == len(trajectory.turns)
    # the final answer
    answer = next(e for e in events if e["type"] == "answer")["answer"]
    assert answer["headline"].startswith(expect.answer_starts)
    assert answer["sections"][0]["title"] == "Investigation"
    assert answer["skill"] == "root-cause-analysis@1.0.0"
    assert bool(answer["caveats"]) is expect.partial
    titles = [section["title"] for section in answer["sections"]]
    assert titles == (["Investigation", "Caveats"] if expect.partial else ["Investigation"])
    # the plan streamed as it went
    plan = [e["message"] for e in events if e["type"] == "status" and e["stage"] == "investigate"]
    assert plan[0] == "Investigating"
    assert plan[1:] == [str(t.reply["thought"]) for t in trajectory.turns if t.after != STOP]
    # and, for the progress view, each step as the task board has it (P9.9): the start with
    # its step budget, each turn's plan note, then the tool call it made and its decision
    steps = [e for e in events if e["type"] == "agent_step"]
    assert {e["task_id"] for e in steps} == {investigation["task_id"]}
    assert (steps[0]["kind"], steps[0]["max_steps"]) == ("started", max_steps)
    plan_notes = [e["text"] for e in steps if e["kind"] == "plan"]
    assert plan_notes == plan[1:]
    calls = [e["tool"] for e in steps if e["kind"] == "tool"]
    assert tuple(calls) == expect.tools
    assert all(e["decision"] for e in steps if e["kind"] == "tool")
    order = [e["kind"] for e in steps if e["kind"] in {"plan", "tool"}]
    for i, kind in enumerate(order):
        if kind == "tool":  # a call always follows the plan note of its turn
            assert "plan" in order[:i]
    stopped = [e for e in steps if e["kind"] == "stopped"]
    assert bool(stopped) is expect.partial


@pytest.mark.parametrize("replay", [RECORDED["answered"]], ids=["answered"], indirect=True)
def test_the_answer_is_remembered_and_the_task_ran_for_the_asker(
    replay: tuple[Lab, TrajectoryReplay, TestClient],
) -> None:
    lab, replayer, client = replay
    events = _ask(client, lab, replayer.trajectory.question)
    session_id = events[0]["session_id"]
    (investigation,) = [e for e in events if e["type"] == "investigation"]
    board = lab.container.task_board
    task = next(t for t in board.tasks() if str(t.task_id) == investigation["task_id"])
    assert (task.kind, task.runs_as, task.on_behalf_of) == (
        ANALYST_KIND,
        "agent:agent-analyst",
        ASHA.subject_id,
    )
    assert [n.kind for n in task.notes] == ["plan", "plan"]
    api = lab.container.settings.api
    url = f"{api.base_path}/{api.version}{lab.container.settings.routes.sessions}/{session_id}"
    turns = client.get(url, headers=lab.headers()).json()["turns"]
    assert (turns[-1]["route"], turns[-1]["status"]) == ("L3", "answered")
    assert turns[-1]["headline"].startswith("Shipments are carried mostly")


@pytest.mark.parametrize("replay", [RECORDED["answered"]], ids=["answered"], indirect=True)
def test_the_trace_is_for_whoever_the_task_ran_for(
    replay: tuple[Lab, TrajectoryReplay, TestClient],
) -> None:
    """``GET ROUTE_ASK/tasks/<id>`` (P9.9): the asker and admins read the trace; anyone else
    gets 404, as for a task that doesn't exist."""
    lab, replayer, client = replay
    events = _ask(client, lab, replayer.trajectory.question)
    (investigation,) = [e for e in events if e["type"] == "investigation"]
    api = lab.container.settings.api
    base = f"{api.base_path}/{api.version}{lab.container.settings.routes.ask}/tasks"
    url = f"{base}/{investigation['task_id']}"
    mine = client.get(url, headers=lab.headers())
    assert mine.status_code == 200, mine.text
    trace = mine.json()
    assert trace["task"]["kind"] == ANALYST_KIND
    assert trace["task"]["on_behalf_of"] == ASHA.subject_id
    assert [s["tool"] for s in trace["task"]["steps"]] == list(investigation["tools"])
    assert [n["kind"] for n in trace["task"]["notes"]] == ["plan", "plan"]
    assert trace["children"] == []
    admin = ASHA.model_copy(update={"subject_id": "u-root", "roles": frozenset({Role.ADMIN})})
    assert client.get(url, headers=lab.headers(admin)).status_code == 200
    assert client.get(url, headers=lab.headers(RAVI)).status_code == 404
    missing = f"{base}/00000000-0000-4000-8000-000000000000"
    assert client.get(missing, headers=lab.headers()).status_code == 404
    assert client.get(url).status_code == 401


# ------------------------------------------------------------------ the profile


def test_the_analysts_profile_follows_its_active_skill(
    settings: Settings, telemetry: Telemetry
) -> None:
    lab = Lab(settings, telemetry)
    slot = lab.container.skill_slots["root-cause-analysis"]
    profile = analyst_profile(slot, turn_max_tokens=500)
    assert (profile.kind, profile.tools) == (ANALYST_KIND, ANALYST_TOOLS)
    assert profile.instructions == slot.instructions
    assert profile.instructions.startswith("# Root cause analysis")


def test_the_analyst_is_offered_only_tools_its_asker_may_use(
    settings: Settings, telemetry: Telemetry
) -> None:
    lab = Lab(settings, telemetry)
    runtime = lab.container.agent(
        analyst_profile(lab.container.skill_slots["root-cause-analysis"], turn_max_tokens=500)
    )

    def envelope(roles: frozenset[Role]) -> TaskEnvelope:
        person = ASHA.model_copy(update={"roles": roles})
        return TaskEnvelope(
            kind=ANALYST_KIND,
            principal=agent_principal(ANALYST_KIND, "Analyst", person),
            scopes=frozenset(ANALYST_TOOLS),
            budget=Budget(max_steps=3, max_input_tokens=1000),
            created_at=lab.container.clock.now(),
        )

    viewer = [t.name for t in runtime.tools_for(envelope(frozenset({Role.VIEWER})))]
    assert viewer == [
        "insights.explain_change",
        "query.ask",
        "skills.list_skills",
        "skills.load_skill",
    ]
    analyst = [t.name for t in runtime.tools_for(envelope(frozenset({Role.ANALYST})))]
    assert {"semantic.search", "semantic.describe"} <= set(analyst)


def test_the_agent_acts_for_the_asker_with_their_rights() -> None:
    agent = agent_principal(ANALYST_KIND, "Analyst", ASHA)
    assert (agent.kind, agent.subject_id, agent.on_behalf_of) == (
        PrincipalKind.AGENT,
        "agent-analyst",
        ASHA.subject_id,
    )
    assert (agent.roles, agent.db_role) == (ASHA.roles, ASHA.db_role)


DEVIATED = RECORDED["answered"].model_copy(
    update={
        "turns": (
            RECORDED["answered"].turns[0],
            RECORDED["answered"].turns[1].model_copy(update={"after": "insights.explain_change"}),
        )
    }
)


@pytest.mark.parametrize("replay", [DEVIATED], ids=["deviated"], indirect=True)
def test_an_agent_that_leaves_its_recorded_path_fails_the_replay(
    replay: tuple[Lab, TrajectoryReplay, TestClient],
) -> None:
    lab, replayer, client = replay
    events = _ask(client, lab, replayer.trajectory.question)
    assert replayer.remaining == 1  # the second turn was refused: the agent had called query.ask
    assert events[-1]["outcome"] == "failed"
    assert any(e["type"] == "error" and e["stage"] == "investigate" for e in events)


def test_with_l3_off_the_lane_says_it_isnt_available(
    settings: Settings, telemetry: Telemetry
) -> None:
    off = settings.model_copy(
        update={"agent": settings.agent.model_copy(update={"l3_enabled": False})}
    )
    lab = Lab(off, telemetry)
    with TestClient(create_app(container=lab.container)) as client:
        events = _ask(client, lab, "why did shipments drop")
    assert events[-1]["outcome"] == "not_available"
    assert not any(e["type"] == "investigation" for e in events)


def test_the_golden_set_runs_with_l3_off(settings: Settings) -> None:
    from app.evals import _settings_for

    assert _settings_for(settings, "replay").agent.l3_enabled is False
