"""The Growth Advisor (P9.5), from replayed trajectories: a request for advice at
ROUTE_INSIGHTS/advice becomes an agent task on the governed path; it reads the open growth
opportunities, checks them, and answers with suggestions. Whatever path it takes, a
suggestion never comes back without a complete test design: an answer missing one is refused
and sent back, and a stopped run whose wrap-up still lacks one ends with no suggestions."""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from harness.agents import (
    GROWTH_KIND,
    GROWTH_SKILL,
    GROWTH_TOOLS,
    TestDesign,
    advice_or_note,
    check_advice,
    growth_profile,
    parse_advice,
)
from harness.config import Settings
from harness.core import Role
from harness.insights.narration import PURPOSE as NARRATION
from harness.observability import Telemetry
from testkit.asklab import ASHA, Lab
from testkit.narration import PEER
from testkit.trajectories import STOP, Trajectory, TrajectoryReplay, trajectories

RECORDED = trajectories(GROWTH_KIND)
ANALYST = ASHA.model_copy(update={"roles": frozenset({Role.ANALYST})})
NARRATED = json.dumps(
    {
        "headline": "Hyderabad earns a third of its peers per order.",
        "what_happened": "Its revenue per order is well below the top quarter of cities.",
        "why_it_matters": "There is an estimated amount at stake.",
        "next_step": "Try raising basket size there.",
    }
)
DESIGN_FIELDS = tuple(TestDesign.model_fields)


def _advise(client: TestClient, lab: Lab, focus: str, who: Any = ANALYST) -> Any:
    settings = lab.container.settings
    url = f"{settings.api.base_path}/{settings.api.version}{settings.routes.insights}/advice"
    return client.post(url, json={"domain": "sales", "focus": focus}, headers=lab.headers(who))


def _assert_complete_designs(advice: dict[str, Any]) -> None:
    for suggestion in advice["suggestions"]:
        design = suggestion["test_design"]
        assert set(design) == set(DESIGN_FIELDS)
        for field in DESIGN_FIELDS:
            assert design[field], (suggestion["title"], field)
        assert all(g.strip() for g in design["guardrails"])


@pytest.fixture
def replay(
    request: pytest.FixtureRequest, settings: Settings, telemetry: Telemetry
) -> Iterator[tuple[Lab, TrajectoryReplay, TestClient]]:
    trajectory: Trajectory = request.param
    agent = settings.agent.model_copy(update=trajectory.settings)
    lab = Lab(settings.model_copy(update={"agent": agent}), telemetry)
    replayer = TrajectoryReplay(trajectory)
    lab.llm._responses[trajectory.purpose] = replayer
    lab.llm._responses[NARRATION] = NARRATED
    with TestClient(create_app(container=lab.container)) as client:
        client.portal.call(lambda: lab.container.insights.record(PEER))  # type: ignore[union-attr]
        yield lab, replayer, client


@pytest.mark.parametrize("replay", list(RECORDED.values()), ids=list(RECORDED), indirect=True)
def test_replayed_trajectories_always_carry_a_test_design(
    replay: tuple[Lab, TrajectoryReplay, TestClient],
) -> None:
    lab, replayer, client = replay
    trajectory = replayer.trajectory
    response = _advise(client, lab, trajectory.question)
    assert response.status_code == 200, response.text
    body = response.json()
    assert replayer.remaining == 0  # every recorded turn was asked for, in order
    expect = trajectory.expect
    assert body["status"] == ("partial" if expect.partial else "answered")
    assert tuple(body["tools"]) == expect.tools
    assert body["stopped"] == expect.stopped
    assert body["skill"] == "growth-playbooks@1.0.0"
    max_steps = lab.container.settings.agent.advisor_max_steps
    assert body["steps"] <= max_steps + any(t.after == STOP for t in trajectory.turns)
    advice = body["advice"]
    assert advice["summary"].startswith(expect.answer_starts)
    _assert_complete_designs(advice)
    # the tools ran for real through the gateway: the digest the agent read held the finding
    digest = next(
        m.content
        for r in replayer.requests
        for m in r.messages
        if m.content.startswith("Result of insights.preview_digest:")
    )
    assert "Hyderabad" in digest
    assert "Laya: hold" in digest
    # the task's own context: what it was asked, and for whom
    assert replayer.requests[0].messages[-1].content.startswith("Your task:")
    assert trajectory.question in replayer.requests[0].messages[-1].content
    task = next(t for t in lab.container.task_board.tasks() if str(t.task_id) == body["task_id"])
    assert (task.kind, task.on_behalf_of) == (GROWTH_KIND, ANALYST.subject_id)


@pytest.mark.parametrize(
    "replay",
    [RECORDED["incomplete_design_refused"]],
    ids=["incomplete_design_refused"],
    indirect=True,
)
def test_an_answer_without_a_full_test_design_is_sent_back(
    replay: tuple[Lab, TrajectoryReplay, TestClient],
) -> None:
    lab, replayer, client = replay
    body = _advise(client, lab, replayer.trajectory.question).json()
    refusal = replayer.requests[2].messages[-1].content
    assert refusal.startswith("Result of finish: Your answer was refused")
    assert "test_design" in refusal
    assert "sample" in refusal
    assert "guardrails" in refusal
    (suggestion,) = body["advice"]["suggestions"]
    assert suggestion["test_design"]["sample"].startswith("Every Hyderabad customer")


@pytest.mark.parametrize("replay", [RECORDED["budget_stop"]], ids=["budget_stop"], indirect=True)
def test_a_stopped_advisor_whose_wrap_up_lacks_a_design_gives_no_suggestions(
    replay: tuple[Lab, TrajectoryReplay, TestClient],
) -> None:
    lab, replayer, client = replay
    body = _advise(client, lab, replayer.trajectory.question).json()
    assert body["status"] == "partial"
    assert body["advice"]["suggestions"] == []
    assert "query.ask" in body["advice"]["unchecked"]  # what it found, assembled


def test_advice_is_only_for_those_who_may_send_a_digest(
    settings: Settings, telemetry: Telemetry
) -> None:
    lab = Lab(settings, telemetry)
    with TestClient(create_app(container=lab.container)) as client:
        assert _advise(client, lab, "anything", who=ASHA).status_code == 403


# ------------------------------------------------------------------ the finish check


VALID: dict[str, Any] = json.loads(str(RECORDED["answered"].turns[-1].reply["answer"]))


def test_a_complete_answer_passes_the_check() -> None:
    answer = json.dumps(VALID)
    assert check_advice(answer) is None
    assert check_advice(f"```json\n{answer}\n```") is None  # a fenced answer still parses
    nothing = {"summary": "Nothing worth testing.", "suggestions": []}
    assert check_advice(json.dumps(nothing)) is None


@pytest.mark.parametrize("field", DESIGN_FIELDS)
def test_every_test_design_field_is_required(field: str) -> None:
    for broken in ("missing", "blank"):
        advice = json.loads(json.dumps(VALID))
        design = advice["suggestions"][0]["test_design"]
        if broken == "missing":
            del design[field]
        else:
            design[field] = [] if field == "guardrails" else "  "
        problem = check_advice(json.dumps(advice))
        assert field in (problem or ""), (field, broken)


def test_other_answers_are_refused_with_a_reason() -> None:
    assert "JSON only" in (check_advice("Try bundles in Hyderabad.") or "")
    no_design = json.loads(json.dumps(VALID))
    del no_design["suggestions"][0]["test_design"]
    assert "test_design" in (check_advice(json.dumps(no_design)) or "")
    too_many = {**VALID, "suggestions": VALID["suggestions"] * 4}
    assert "at most 3" in (check_advice(json.dumps(too_many)) or "")


def test_an_assembled_partial_answer_becomes_advice_without_suggestions() -> None:
    advice = advice_or_note("query.ask: {...}")
    assert advice.suggestions == ()
    assert advice.unchecked == "query.ask: {...}"
    assert parse_advice(json.dumps(VALID)).suggestions[0].test_design.guardrails


# ------------------------------------------------------------------ the profile


def test_the_advisors_profile_follows_its_active_skill(
    settings: Settings, telemetry: Telemetry
) -> None:
    lab = Lab(settings, telemetry)
    slot = lab.container.skill_slots[GROWTH_SKILL]
    profile = growth_profile(slot, turn_max_tokens=500)
    assert (profile.kind, profile.tools) == (GROWTH_KIND, GROWTH_TOOLS)
    assert profile.instructions.startswith("# Growth playbooks")
    assert GROWTH_KIND in lab.container.task_handlers
