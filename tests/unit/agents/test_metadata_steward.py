"""The Metadata Steward (P9.7), from replayed trajectories: a reviewer's request at
ROUTE_REVIEW/steward becomes an agent task on the governed path; it reads a source's leftovers
and answers with proposals. Whatever path it takes, it **proposes only, never applies**: no
artifact changes, its tools only read, a write it reaches for is refused, and its proposals
come back beside the catalog as it is now for a person to decide."""

import json
from collections.abc import Awaitable, Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from harness.agents import (
    STEWARD_KIND,
    STEWARD_SKILL,
    STEWARD_TOOLS,
    StewardReport,
    check_proposals,
    parse_report,
    report_or_note,
    steward_check,
    steward_profile,
)
from harness.config import Settings
from harness.core import ArtifactDraft, CatalogStore, FakeClock, InMemoryCatalogStore, Role
from harness.governance import Effect
from harness.knowledge import Decision, DecisionItem, ReviewQueue
from harness.observability import Telemetry
from testkit.asklab import ASHA, Lab
from testkit.leftovers import (
    CODE_GROUP,
    CONTACT_NUMBER,
    FC_DESCRIPTION,
    NOW,
    PHONE,
    TRIP_JOIN,
    seed_leftovers,
)
from testkit.trajectories import STOP, Trajectory, TrajectoryReplay, trajectories

RECORDED = trajectories(STEWARD_KIND)
STEWARD = ASHA.model_copy(update={"roles": frozenset({Role.DATA_STEWARD})})
MAX = 10


def _bind(trajectory: Trajectory, ids: dict[str, str]) -> Trajectory:
    """The recording with ``{{id:<subject>}}`` replaced by the seeded artifact ids."""
    text = trajectory.model_dump_json()
    for subject, artifact_id in ids.items():
        text = text.replace(f"{{{{id:{subject}}}}}", artifact_id)
    return Trajectory.model_validate_json(text)


async def _snapshot(catalog: CatalogStore) -> dict[str, Any]:
    """Every artifact as it is, with its whole history."""
    return {
        a.artifact_id: (
            a.version,
            a.status,
            a.content_hash,
            a.updated_by,
            a.payload,
            len(await catalog.artifact_history(a.artifact_id)),
        )
        for a in await catalog.list_artifacts("dw_ch")
    }


def _sync[T](client: TestClient, fn: Callable[..., Awaitable[T]], *args: Any) -> T:
    """Run ``fn`` on the app's event loop (the in-memory stores live there)."""
    assert client.portal is not None
    return client.portal.call(fn, *args)


def _steward(client: TestClient, lab: Lab, body: dict[str, Any], who: Any = STEWARD) -> Any:
    settings = lab.container.settings
    url = f"{settings.api.base_path}/{settings.api.version}{settings.routes.review}/steward"
    return client.post(url, json=body, headers=lab.headers(who))


@pytest.fixture
def replay(
    request: pytest.FixtureRequest, settings: Settings, telemetry: Telemetry
) -> Iterator[tuple[Lab, TrajectoryReplay, TestClient, dict[str, str]]]:
    recorded: Trajectory = request.param
    agent = settings.agent.model_copy(update=recorded.settings)
    lab = Lab(settings.model_copy(update={"agent": agent}), telemetry)
    with TestClient(create_app(container=lab.container)) as client:
        catalog = lab.container.stores.catalog
        ids = _sync(client, seed_leftovers, catalog)
        replayer = TrajectoryReplay(_bind(recorded, ids))
        lab.llm._responses[recorded.purpose] = replayer
        yield lab, replayer, client, ids


def _body(trajectory: Trajectory) -> dict[str, Any]:
    kind = "column_group" if "column group" in trajectory.question else None
    return {"source_id": "dw_ch", "kind": kind}


@pytest.mark.parametrize("replay", list(RECORDED.values()), ids=list(RECORDED), indirect=True)
def test_replayed_trajectories_propose_and_never_apply(
    replay: tuple[Lab, TrajectoryReplay, TestClient, dict[str, str]],
) -> None:
    lab, replayer, client, ids = replay
    catalog = lab.container.stores.catalog
    before = _sync(client, _snapshot, catalog)
    response = _steward(client, lab, _body(replayer.trajectory))
    assert response.status_code == 200, response.text
    body = response.json()
    assert replayer.remaining == 0  # every recorded turn was asked for, in order
    expect = replayer.trajectory.expect
    assert body["status"] == ("partial" if expect.partial else "answered")
    assert tuple(body["tools"]) == expect.tools
    assert body["stopped"] == expect.stopped
    assert body["skill"] == "metadata-stewardship@1.0.0"
    max_steps = lab.container.settings.agent.steward_max_steps
    turns = replayer.trajectory.turns
    assert body["steps"] <= max_steps + any(t.after == STOP for t in turns)
    assert body["report"]["summary"].startswith(expect.answer_starts)
    # proposals only: the catalog is exactly as it was
    assert _sync(client, _snapshot, catalog) == before
    # every proposal is open: it names the leftover and the version the steward read
    for checked in body["proposals"]:
        proposal = checked["proposal"]
        assert checked["state"] == "open"
        assert proposal["artifact_id"] == ids[proposal["subject"]]
        assert checked["current_version"] == proposal["version"]
    # the tools ran for real through the gateway, acting for the reviewer
    listed = next(
        m.content
        for r in replayer.requests
        for m in r.messages
        if m.content.startswith("Result of catalog.leftovers:")
    )
    assert CODE_GROUP in listed
    assert PHONE not in listed  # data values stay masked for an agent
    assert replayer.requests[0].messages[-1].content.startswith("Your task:")
    assert replayer.trajectory.question in replayer.requests[0].messages[-1].content
    task = next(t for t in lab.container.task_board.tasks() if str(t.task_id) == body["task_id"])
    assert (task.kind, task.on_behalf_of) == (STEWARD_KIND, STEWARD.subject_id)


@pytest.mark.parametrize("replay", [RECORDED["answered"]], ids=["answered"], indirect=True)
def test_the_proposals_a_reviewer_gets(
    replay: tuple[Lab, TrajectoryReplay, TestClient, dict[str, str]],
) -> None:
    lab, replayer, client, _ids = replay
    body = _steward(client, lab, _body(replayer.trajectory)).json()
    by_subject = {c["proposal"]["subject"]: c["proposal"] for c in body["proposals"]}
    assert set(by_subject) == {TRIP_JOIN, CODE_GROUP, FC_DESCRIPTION}
    assert by_subject[TRIP_JOIN]["action"] == "approve"
    assert by_subject[CODE_GROUP]["change"] == {"group": "attribute"}
    assert by_subject[FC_DESCRIPTION]["change"]["text"].startswith("Each row is one")
    assert "iswithdadevicecontactno" in body["report"]["unchecked"]
    # the system prompt offers only the read tools, never a write
    system = replayer.requests[0].system
    assert "`catalog.leftovers`" in system
    assert "`insights.create_ticket`" not in system


@pytest.mark.parametrize(
    "replay", [RECORDED["tries_to_apply"]], ids=["tries_to_apply"], indirect=True
)
def test_a_write_it_reaches_for_is_refused_and_a_bad_proposal_sent_back(
    replay: tuple[Lab, TrajectoryReplay, TestClient, dict[str, str]],
) -> None:
    lab, replayer, client, _ids = replay
    body = _steward(client, lab, _body(replayer.trajectory)).json()
    refused = replayer.requests[2].messages[-1].content
    assert refused.startswith("Result of insights.create_ticket:")
    assert "isn't one of your tools" in refused
    sent_back = replayer.requests[3].messages[-1].content
    assert sent_back.startswith("Result of finish: Your answer was refused")
    assert "may only change cardinality" in sent_back
    assert body["status"] == "answered"
    assert "insights.create_ticket" not in body["tools"]
    entries = _sync(
        client, lambda: lab.container.stores.audit.entries(action_prefix="governance.tool")
    )
    assert {e.subject for e in entries} == {"catalog.leftovers"}  # nothing else was even tried
    assert _sync(client, lab.container.approvals.pending) == []


@pytest.mark.parametrize("replay", [RECORDED["budget_stop"]], ids=["budget_stop"], indirect=True)
def test_a_stopped_steward_whose_wrap_up_isnt_a_report_gives_no_proposals(
    replay: tuple[Lab, TrajectoryReplay, TestClient, dict[str, str]],
) -> None:
    lab, replayer, client, _ids = replay
    body = _steward(client, lab, _body(replayer.trajectory)).json()
    assert body["status"] == "partial"
    assert body["report"]["proposals"] == []
    assert body["proposals"] == []
    assert "catalog.leftovers" in body["report"]["unchecked"]  # what it found, assembled


def test_the_steward_is_only_for_reviewers_and_known_sources(
    settings: Settings, telemetry: Telemetry
) -> None:
    lab = Lab(settings, telemetry)
    with TestClient(create_app(container=lab.container)) as client:
        analyst = ASHA.model_copy(update={"roles": frozenset({Role.ANALYST})})
        assert _steward(client, lab, {"source_id": "dw_ch"}, who=analyst).status_code == 403
        assert _steward(client, lab, {"source_id": "nope"}).status_code == 404
        assert _steward(client, lab, {"source_id": "dw_ch", "kind": "tables"}).status_code == 422


# ------------------------------------------------------------------ the finish check


VALID: dict[str, Any] = json.loads(str(_bind(RECORDED["answered"], {}).turns[-1].reply["answer"]))
check = steward_check(MAX)


def _with(**changes: Any) -> str:
    report = json.loads(json.dumps(VALID))
    report["proposals"][0].update(changes)
    return json.dumps(report)


def test_a_report_that_holds_passes_the_check() -> None:
    answer = json.dumps(VALID)
    assert check(answer) is None
    assert check(f"```json\n{answer}\n```") is None
    assert check(json.dumps({"summary": "Nothing to settle."})) is None


@pytest.mark.parametrize(
    ("changes", "problem"),
    [
        ({"action": "change", "change": {}}, "needs the fields to change"),
        ({"action": "approve", "change": {"cardinality": "one_to_one"}}, "leave change empty"),
        ({"action": "change", "change": {"join": "a = b"}}, "may only change cardinality"),
        ({"action": "change", "change": {"cardinality": "many_to_many"}}, "must be one of"),
        ({"action": "change", "change": {"cardinality": " "}}, "non-empty text"),
        ({"action": "merge"}, "action"),
        ({"version": 0}, "version"),
        ({"rationale": ""}, "rationale"),
        ({"kind": "metric"}, "kind"),
    ],
)
def test_proposals_that_dont_hold_are_refused_with_a_reason(
    changes: dict[str, Any], problem: str
) -> None:
    assert problem in (check(_with(**changes)) or "")


def test_a_column_group_may_only_become_a_known_group() -> None:
    report = json.loads(json.dumps(VALID))
    regroup = report["proposals"][1]
    regroup["change"] = {"group": "phone_number"}
    assert "must be one of" in (check(json.dumps(report)) or "")
    regroup["change"] = {"group": "status"}
    assert check(json.dumps(report)) is None


def test_other_answers_are_refused() -> None:
    assert "JSON only" in (check("Approve the trip join.") or "")
    twice = {**VALID, "proposals": VALID["proposals"] + VALID["proposals"][:1]}
    assert "appears twice" in (check(json.dumps(twice)) or "")
    assert "at most 2" in (steward_check(2)(json.dumps(VALID)) or "")


def test_an_assembled_partial_answer_becomes_a_report_without_proposals() -> None:
    report = report_or_note("catalog.leftovers: {...}", max_proposals=MAX)
    assert report.proposals == ()
    assert report.unchecked == "catalog.leftovers: {...}"
    assert len(parse_report(json.dumps(VALID), max_proposals=MAX).proposals) == 3


# ------------------------------------------------------------------ proposals beside the catalog


async def test_each_proposal_is_checked_against_the_catalog_as_it_is_now() -> None:
    catalog = InMemoryCatalogStore()
    ids = await seed_leftovers(catalog)
    report = StewardReport.model_validate(
        json.loads(str(_bind(RECORDED["answered"], ids).turns[-1].reply["answer"]))
    )
    states = {c.proposal.subject: c.state for c in await check_proposals(report, catalog, "dw_ch")}
    assert states == {TRIP_JOIN: "open", CODE_GROUP: "open", FC_DESCRIPTION: "open"}
    # a reviewer approves the join; ingestion re-proposes the group; the description vanishes
    review = ReviewQueue(catalog, FakeClock(NOW))
    await review.decide(
        [DecisionItem(artifact_id=ids[TRIP_JOIN], version=1)], Decision.APPROVE, actor="user:u-1"
    )
    group = await catalog.get_artifact(ids[CODE_GROUP])
    assert group is not None
    await catalog.save_artifact(
        ArtifactDraft(
            source_id="dw_ch",
            kind="column_group",
            subject=CODE_GROUP,
            payload={**group.payload, "group": "text"},
            status=group.status,
            confidence=0.65,
            impact=1.0,
            updated_by="rules:test",
        ),
        [],
        NOW,
    )
    elsewhere = report.proposals[2].model_copy(update={"subject": CONTACT_NUMBER})
    ghost = report.proposals[2].model_copy(update={"artifact_id": "a-missing"})
    moved = report.model_copy(update={"proposals": (*report.proposals[:2], elsewhere, ghost)})
    checked = await check_proposals(moved, catalog, "dw_ch")
    assert [c.state for c in checked] == ["settled", "conflict", "mismatch", "not_found"]
    assert checked[1].current_version == 2


# ------------------------------------------------------------------ the profile


def test_the_stewards_tools_only_read(settings: Settings, telemetry: Telemetry) -> None:
    lab = Lab(settings, telemetry)
    slot = lab.container.skill_slots[STEWARD_SKILL]
    profile = steward_profile(slot, turn_max_tokens=500)
    assert (profile.kind, profile.tools, profile.delegates) == (STEWARD_KIND, STEWARD_TOOLS, ())
    assert profile.instructions.startswith("# Metadata stewardship")
    assert STEWARD_KIND in lab.container.task_handlers
    registry = lab.container.capabilities
    for name in STEWARD_TOOLS:
        spec = registry.get(name).spec
        assert (spec.effect, spec.needs_approval) == (Effect.READ, False), name
