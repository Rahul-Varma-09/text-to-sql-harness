"""Approvals (ROUTE_APPROVALS) and administration (ROUTE_ADMIN) over HTTP (P6.10): the
inbox and decisions, the policy, tokens and the kill switch, audit search, and the task
board with its live stream."""

import asyncio
import json
from collections.abc import Iterator
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.container import Container, build_container
from app.factory import create_app
from harness.config import Settings
from harness.core import Budget, Principal, PrincipalKind, Role, TaskEnvelope, TaskResult, TaskToken
from harness.governance import ApprovalRequest, CapabilityToken
from harness.observability import Telemetry
from harness.orchestration import InProcessOrchestrator, TaskContext

PASSWORD = "correct horse battery"


@pytest.fixture
def container(settings: Settings, telemetry: Telemetry) -> Container:
    return build_container(settings, telemetry=telemetry)


@pytest.fixture
def client(container: Container) -> Iterator[TestClient]:
    with TestClient(create_app(container=container)) as client:
        yield client


def _base(settings: Settings, route: str) -> str:
    return f"{settings.api.base_path}/{settings.api.version}{getattr(settings.routes, route)}"


class People:
    """Users signed in over HTTP; their principals for building held calls."""

    def __init__(self, client: TestClient, settings: Settings) -> None:
        self.client = client
        self.auth = _base(settings, "auth")
        self.headers: dict[str, dict[str, str]] = {}
        self.principals: dict[str, Principal] = {}

    def add(self, name: str, *roles: Role) -> dict[str, str]:
        container: Container = self.client.app.state.container  # type: ignore[attr-defined]
        email = f"{name}@example.in"
        user = self.client.portal.call(  # type: ignore[union-attr]
            lambda: container.auth.create_user(
                email=email, display_name=name, password=PASSWORD, roles=frozenset(roles)
            )
        )
        pair = self.client.portal.call(  # type: ignore[union-attr]
            lambda: container.auth.login(email, PASSWORD, client=email)
        )
        self.headers[name] = {"Authorization": f"Bearer {pair.access_token}"}
        self.principals[name] = Principal(
            subject_id=user.user_id,
            kind=PrincipalKind.USER,
            display_name=name,
            roles=frozenset(roles),
        )
        return self.headers[name]


@pytest.fixture
def people(client: TestClient, settings: Settings) -> People:
    people = People(client, settings)
    people.add("asha", Role.ANALYST)
    people.add("ravi", Role.APPROVER)
    people.add("root", Role.ADMIN)
    people.add("vik", Role.VIEWER)
    return people


def _hold(client: TestClient, container: Container, requester: Principal) -> str:
    """A call held for approval, as the gateway would hold it."""

    async def hold() -> str:
        issued = await container.tool_tokens.issue(
            requester, frozenset({"query.*"}), budget_units=10, by=requester
        )
        claims: CapabilityToken = issued.claims
        approval_id = f"approval-{uuid4().hex}"
        spec = container.capabilities.get("query.conversation").spec
        await container.approvals.request(
            ApprovalRequest(
                approval_id=approval_id,
                call_id=f"call-{uuid4().hex}",
                tool=spec.name,
                version=spec.version,
                claims=claims,
                roles=requester.roles,
                arguments={"session_id": "no-such-session"},
                requested_at=container.clock.now(),
            )
        )
        return approval_id

    return client.portal.call(hold)  # type: ignore[union-attr]


# ------------------------------------------------------------------ approvals


def test_the_inbox_shows_what_each_person_may_decide(
    client: TestClient, container: Container, people: People, settings: Settings
) -> None:
    approvals = _base(settings, "approvals")
    approval_id = _hold(client, container, people.principals["asha"])
    (item,) = client.get(approvals, headers=people.headers["ravi"]).json()
    assert item["approval_id"] == approval_id
    assert item["tool"] == "query.conversation"
    assert item["arguments"] == {"session_id": "no-such-session"}
    assert item["requested_by"] == f"user:{people.principals['asha'].subject_id}"
    assert (item["status"], item["can_decide"], item["can_cancel"]) == ("pending", True, False)
    assert "claims" not in item
    assert "token" not in json.dumps(item)  # never the token
    assert client.get(approvals, headers=people.headers["asha"]).json() == []  # her own call
    assert client.get(approvals, headers=people.headers["vik"]).json() == []  # not an approver
    mine = client.get(f"{approvals}/{approval_id}", headers=people.headers["asha"]).json()
    assert (mine["can_decide"], mine["can_cancel"]) == (False, True)
    hidden = client.get(f"{approvals}/{approval_id}", headers=people.headers["vik"])
    assert hidden.status_code == 404


def test_approving_runs_the_call_and_reports_how_it_went(
    client: TestClient, container: Container, people: People, settings: Settings
) -> None:
    approvals = _base(settings, "approvals")
    approval_id = _hold(client, container, people.principals["asha"])
    refused = client.post(
        f"{approvals}/{approval_id}/approve", json={}, headers=people.headers["asha"]
    )
    assert refused.status_code == 403  # four eyes
    done = client.post(
        f"{approvals}/{approval_id}/approve", json={"note": "fine"}, headers=people.headers["ravi"]
    )
    assert done.status_code == 200
    body = done.json()
    assert body["approval"]["status"] == "failed"  # it ran: the session doesn't exist
    assert body["approval"]["decided_by"] == f"user:{people.principals['ravi'].subject_id}"
    assert body["approval"]["outcome"]["decision"] == "failed"
    assert body["message"]  # why it failed, from the tool
    again = client.post(
        f"{approvals}/{approval_id}/approve", json={}, headers=people.headers["ravi"]
    )
    assert again.status_code == 409


def test_rejecting_needs_a_reason_and_cancelling_is_for_the_requester(
    client: TestClient, container: Container, people: People, settings: Settings
) -> None:
    approvals = _base(settings, "approvals")
    first = _hold(client, container, people.principals["asha"])
    empty = client.post(
        f"{approvals}/{first}/reject", json={"reason": ""}, headers=people.headers["ravi"]
    )
    assert empty.status_code == 422
    rejected = client.post(
        f"{approvals}/{first}/reject",
        json={"reason": "wrong channel"},
        headers=people.headers["ravi"],
    ).json()
    assert (rejected["approval"]["status"], rejected["approval"]["note"]) == (
        "rejected",
        "wrong channel",
    )
    second = _hold(client, container, people.principals["asha"])
    assert (
        client.post(
            f"{approvals}/{second}/cancel", json={}, headers=people.headers["ravi"]
        ).status_code
        == 403
    )
    cancelled = client.post(
        f"{approvals}/{second}/cancel", json={}, headers=people.headers["asha"]
    ).json()
    assert cancelled["approval"]["status"] == "cancelled"


def test_approvals_need_a_signed_in_user(client: TestClient, settings: Settings) -> None:
    assert client.get(_base(settings, "approvals")).status_code == 401


# ------------------------------------------------------------------ admin


def test_admin_pages_are_for_admins(client: TestClient, people: People, settings: Settings) -> None:
    admin = _base(settings, "admin")
    for path in ("policy", "tokens", "kill-switch", "audit", "tasks"):
        assert client.get(f"{admin}/{path}", headers=people.headers["ravi"]).status_code == 403
        assert client.get(f"{admin}/{path}", headers=people.headers["root"]).status_code == 200


def test_the_policy_in_force(client: TestClient, people: People, settings: Settings) -> None:
    body = client.get(f"{_base(settings, 'admin')}/policy", headers=people.headers["root"]).json()
    assert body["version"].startswith("v2@")
    assert (body["file"], body["default"]) == (settings.governance.policy_file, "deny")
    rules = {r["id"]: r for r in body["document"]["rules"]}
    assert rules["agents-search-narrowly"]["arguments"]["top_k"]["min"] == 21
    assert body["document"]["clear"][0]["fields"] == ["columns[].top_values"]


def test_tokens_show_what_became_of_them_and_can_be_revoked(
    client: TestClient, container: Container, people: People, settings: Settings
) -> None:
    admin = _base(settings, "admin")
    asha = people.principals["asha"]

    async def issue() -> tuple[str, str]:
        parent = await container.tool_tokens.issue(
            asha, frozenset({"query.*"}), budget_units=5, by=asha
        )
        child = await container.tool_tokens.narrow(
            parent.token, frozenset({"query.ask"}), budget_units=2
        )
        return parent.claims.token_id, child.claims.token_id

    parent, child = client.portal.call(issue)  # type: ignore[union-attr]
    listed = client.get(f"{admin}/tokens", headers=people.headers["root"]).json()
    states = {t["token_id"]: t["state"] for t in listed["tokens"]}
    assert (states[parent], states[child]) == ("active", "active")
    assert listed["kill_switch"] == {"engaged": False, "cutoff": None}
    revoke = client.post(
        f"{admin}/tokens/{parent}/revoke", json={"reason": "leaked"}, headers=people.headers["root"]
    )
    assert revoke.status_code == 204
    states = {
        t["token_id"]: t["state"]
        for t in client.get(f"{admin}/tokens", headers=people.headers["root"]).json()["tokens"]
    }
    assert (states[parent], states[child]) == ("revoked", "revoked")  # the child came from it


def test_the_kill_switch(
    client: TestClient, container: Container, people: People, settings: Settings
) -> None:
    admin = _base(settings, "admin")
    asha = people.principals["asha"]
    client.portal.call(  # type: ignore[union-attr]
        lambda: container.tool_tokens.issue(asha, frozenset({"query.*"}), budget_units=5, by=asha)
    )
    assert (
        client.post(
            f"{admin}/kill-switch", json={"reason": ""}, headers=people.headers["root"]
        ).status_code
        == 422
    )
    engaged = client.post(
        f"{admin}/kill-switch", json={"reason": "runaway agent"}, headers=people.headers["root"]
    ).json()
    assert engaged["engaged"] is True
    assert client.get(f"{admin}/kill-switch", headers=people.headers["root"]).json() == engaged
    tokens = client.get(f"{admin}/tokens", headers=people.headers["root"]).json()["tokens"]
    assert {t["state"] for t in tokens} == {"killed"}


def test_audit_search(
    client: TestClient, container: Container, people: People, settings: Settings
) -> None:
    admin = _base(settings, "admin")
    approval_id = _hold(client, container, people.principals["asha"])
    found = client.get(
        f"{admin}/audit", params={"action": "governance.approval"}, headers=people.headers["root"]
    ).json()
    assert [(e["action"], e["subject"]) for e in found] == [
        ("governance.approval.requested", approval_id)
    ]
    by_subject = client.get(
        f"{admin}/audit", params={"subject": approval_id}, headers=people.headers["root"]
    ).json()
    assert len(by_subject) == 1
    assert (
        client.get(
            f"{admin}/audit", params={"limit": 0}, headers=people.headers["root"]
        ).status_code
        == 422
    )


# ------------------------------------------------------------------ the task board


async def _note(envelope: TaskEnvelope, ctx: TaskContext) -> TaskResult:
    await ctx.note("looking at revenue", kind="plan")
    return TaskResult(summary="done")


def _run_task(client: TestClient, container: Container, principal: Principal) -> str:
    async def run() -> str:
        orchestrator = container.orchestrators["background"].inner
        assert isinstance(orchestrator, InProcessOrchestrator)
        if "test.note" not in orchestrator.kinds():
            orchestrator.register("test.note", _note)
        envelope = TaskEnvelope(
            kind="test.note",
            principal=principal,
            scopes=frozenset({"query.*"}),
            budget=Budget(max_steps=2, max_input_tokens=100),
            created_at=container.clock.now(),
        )
        await orchestrator.submit(envelope, TaskToken(token="t", token_id="tok"))  # type: ignore[arg-type]
        await orchestrator.wait(envelope.task_id, 5)
        for _ in range(200):  # the board follows the events
            if any(t.task_id == envelope.task_id and t.done for t in container.task_board.tasks()):
                break
            await asyncio.sleep(0.01)
        return str(envelope.task_id)

    return client.portal.call(run)  # type: ignore[union-attr]


def test_the_task_board(
    client: TestClient, container: Container, people: People, settings: Settings
) -> None:
    admin = _base(settings, "admin")
    task_id = _run_task(client, container, people.principals["asha"])
    (listed,) = client.get(f"{admin}/tasks", headers=people.headers["root"]).json()
    assert (listed["task_id"], listed["status"], listed["summary"]) == (
        task_id,
        "succeeded",
        "done",
    )
    assert listed["notes"][0]["text"] == "looking at revenue"
    detail = client.get(f"{admin}/tasks/{task_id}", headers=people.headers["root"]).json()
    assert (detail["task"]["task_id"], detail["children"]) == (task_id, [])
    assert (
        client.get(
            f"{admin}/tasks", params={"status": "running"}, headers=people.headers["root"]
        ).json()
        == []
    )
    assert client.get(f"{admin}/tasks/{uuid4()}", headers=people.headers["root"]).status_code == 404


def test_the_task_stream_starts_with_a_snapshot(
    client: TestClient, container: Container, people: People, settings: Settings
) -> None:
    task_id = _run_task(client, container, people.principals["asha"])
    with client.stream(
        "POST", f"{_base(settings, 'admin')}/tasks/stream", headers=people.headers["root"]
    ) as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        lines = response.iter_lines()
        assert next(lines) == "event: snapshot"
        snapshot = json.loads(next(lines).removeprefix("data: "))
    assert [t["task_id"] for t in snapshot] == [task_id]
