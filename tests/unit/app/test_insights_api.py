"""Insights over HTTP (ROUTE_INSIGHTS, P7.11): the inbox and its filters, a finding in full,
narration, accepting and dismissing (who may), the digest preview and sending it (held for
approval), tickets, and Laya's thresholds (only the domain's Domain Head edits)."""

import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.container import Container, build_container
from app.factory import create_app
from harness.config import Settings
from harness.core import FakeLlmClient, Finding, Role
from harness.insights.narration import PURPOSE
from harness.observability import Telemetry
from testkit.narration import BILLING, PEER

PASSWORD = "correct horse battery"
PLAIN = json.dumps(
    {
        "headline": "Worth a look this week.",
        "what_happened": "It moved against what was expected.",
        "why_it_matters": "There is an estimated amount at stake.",
        "next_step": "Check it with the owning team.",
    }
)


@pytest.fixture
def container(settings: Settings, telemetry: Telemetry) -> Container:
    return build_container(settings, telemetry=telemetry, llm=FakeLlmClient({PURPOSE: PLAIN}))


@pytest.fixture
def client(container: Container) -> Iterator[TestClient]:
    with TestClient(create_app(container=container)) as client:
        yield client


class Api:
    def __init__(self, client: TestClient, settings: Settings) -> None:
        self.client = client
        self.base = f"{settings.api.base_path}/{settings.api.version}{settings.routes.insights}"
        self.headers: dict[str, dict[str, str]] = {}
        self.container: Container = client.app.state.container  # type: ignore[attr-defined]

    def add(self, name: str, *roles: Role, domains: frozenset[str] = frozenset()) -> None:
        email = f"{name}@example.in"
        c = self.container
        self.client.portal.call(  # type: ignore[union-attr]
            lambda: c.auth.create_user(
                email=email,
                display_name=name,
                password=PASSWORD,
                roles=frozenset(roles),
                domains=domains,
            )
        )
        pair = self.client.portal.call(lambda: c.auth.login(email, PASSWORD, client=email))  # type: ignore[union-attr]
        self.headers[name] = {"Authorization": f"Bearer {pair.access_token}"}

    def record(self, finding: Finding) -> Finding:
        return self.client.portal.call(lambda: self.container.insights.record(finding))  # type: ignore[union-attr]

    def get(self, who: str, path: str, **params: Any) -> Any:
        return self.client.get(f"{self.base}{path}", headers=self.headers[who], params=params)

    def post(self, who: str, path: str, body: Any = None) -> Any:
        return self.client.post(f"{self.base}{path}", headers=self.headers[who], json=body or {})

    def put(self, who: str, path: str, body: Any) -> Any:
        return self.client.put(f"{self.base}{path}", headers=self.headers[who], json=body)


@pytest.fixture
def api(client: TestClient, settings: Settings) -> Api:
    api = Api(client, settings)
    api.add("asha", Role.ANALYST)
    api.add("vik", Role.VIEWER)
    api.add("priya", Role.DOMAIN_HEAD, domains=frozenset({"sales"}))
    api.add("kiran", Role.DOMAIN_HEAD, domains=frozenset({"operations"}))
    api.add("ravi", Role.APPROVER)
    return api


# ------------------------------------------------------------------ the inbox


def test_the_inbox_and_its_filters(api: Api) -> None:
    peer, billing = api.record(PEER), api.record(BILLING)
    page = api.get("vik", "/findings").json()  # everyone reads
    assert page["total"] == 2
    assert [i["id"] for i in page["items"]] == [str(peer.id), str(billing.id)]  # most at stake
    first = page["items"][0]
    assert (first["verdict"], first["validation"], first["impact"]["amount"]) == (
        "hold",
        "verified",
        111723.12,
    )
    assert api.get("vik", "/findings", category="mistake").json()["total"] == 1
    assert api.get("vik", "/findings", kind="growth_opportunity").json()["items"][0]["id"] == str(
        peer.id
    )
    assert api.get("vik", "/findings", domain="operations").json()["total"] == 1
    assert api.get("vik", "/findings", verdict="hold").json()["total"] == 2
    assert api.get("vik", "/findings", verdict="none").json()["total"] == 0
    assert api.get("vik", "/findings", min_impact=5000).json()["total"] == 1
    assert api.get("vik", "/findings", limit=1, offset=1).json()["items"][0]["id"] == str(
        billing.id
    )
    assert api.get("vik", "/findings", status="dismissed").json()["total"] == 0


def test_a_finding_in_full(api: Api) -> None:
    peer = api.record(PEER)
    detail = api.get("vik", f"/findings/{peer.id}").json()
    assert detail["evidence"][0]["measure"]["kind"] == "ratio"
    assert detail["verdict_detail"]["rule_ids"] == ["small-sample", "laya:money"]
    assert detail["validation_detail"]["checks"][0]["status"] == "verified"
    assert (detail["can_decide"], detail["can_send"]) == (False, False)  # a viewer reads only
    assert api.get("asha", f"/findings/{peer.id}").json()["can_decide"] is True
    narrated = api.get("vik", f"/findings/{peer.id}/narration").json()
    assert narrated["headline"] == "Worth a look this week."
    assert api.get("vik", "/findings/00000000-0000-0000-0000-000000000000").status_code == 404


def test_who_accepts_and_dismisses(api: Api) -> None:
    peer, billing = api.record(PEER), api.record(BILLING)
    assert api.post("vik", f"/findings/{peer.id}/accept").status_code == 403
    assert api.post("kiran", f"/findings/{peer.id}/accept").status_code == 403  # another domain
    accepted = api.post("priya", f"/findings/{peer.id}/accept", {"note": "pricing review"})
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "accepted"
    assert accepted.json()["disposition"]["note"] == "pricing review"
    dismissed = api.post("asha", f"/findings/{billing.id}/dismiss", {"note": "known"}).json()
    assert dismissed["status"] == "dismissed"


def test_recheck_needs_a_source(api: Api) -> None:
    peer = api.record(PEER)
    assert api.post("vik", f"/findings/{peer.id}/recheck").status_code == 403
    again = api.post("asha", f"/findings/{peer.id}/recheck").json()
    # .env.test has no compiler: the re-run fails, so Laya holds it for a person
    assert again["validation"] == "failed"
    assert again["verdict"] == "hold"


# ------------------------------------------------------------------ delivery


def test_the_digest_preview_and_sending_it_for_approval(api: Api) -> None:
    peer, billing = api.record(PEER), api.record(BILLING)
    assert api.get("vik", "/digest").status_code == 403  # senders only
    preview = api.get("asha", "/digest").json()
    assert [i["finding_id"] for i in preview["items"]] == [str(peer.id), str(billing.id)]
    assert preview["markdown"].startswith("# Insights digest")
    held = api.post(
        "asha",
        "/digest/send",
        {"finding_ids": [str(peer.id)], "recipients": ["sales-head@example.com"]},
    ).json()
    assert (held["decision"], held["reason"]) == ("held", "approval_required")
    assert held["approval_id"]
    sender = api.container.delivery.sender
    assert sender.sent == []  # type: ignore[attr-defined]
    bad = api.post("asha", "/digest/send", {"finding_ids": [str(peer.id)], "recipients": ["nope"]})
    assert bad.status_code == 422


def test_a_ticket_is_held_for_approval(api: Api) -> None:
    billing = api.record(BILLING)
    held = api.post("priya", f"/findings/{billing.id}/ticket", {"priority": "high"}).json()
    assert held["decision"] == "held"
    assert api.post("vik", f"/findings/{billing.id}/ticket").status_code == 403


# ------------------------------------------------------------------ thresholds


def test_thresholds_are_read_by_all_and_set_by_the_domain_head(api: Api) -> None:
    view = api.get("vik", "/thresholds").json()
    assert view["defaults"] == {"min_sample": 30, "max_freshness_h": 24.0, "min_confidence": 0.6}
    domains = {d["domain"]: d for d in view["domains"]}
    assert set(domains) >= {"sales", "operations"}
    assert domains["sales"]["can_edit"] is False
    assert any(
        r["id"] == "small-sample" and r["when"] == {"sample_size": {"lt": "$min_sample"}}
        for r in view["rules"]
    )
    assert api.put("asha", "/thresholds/sales", {"min_sample": 5}).status_code == 403
    assert api.put("kiran", "/thresholds/sales", {"min_sample": 5}).status_code == 403
    changed = api.put("priya", "/thresholds/sales", {"min_sample": 50, "note": "thin data"}).json()
    sales = next(d for d in changed["domains"] if d["domain"] == "sales")
    assert (sales["thresholds"]["min_sample"], sales["overridden"], sales["can_edit"]) == (
        50,
        ["min_sample"],
        True,
    )
    assert api.put("priya", "/thresholds/sales", {"min_confidence": 2}).status_code == 422
    cleared = api.put("priya", "/thresholds/sales", {"min_sample": None}).json()
    assert next(d for d in cleared["domains"] if d["domain"] == "sales")["overridden"] == []
    api.put("priya", "/thresholds/sales", {"max_freshness_h": 48})
    reset = api.client.delete(f"{api.base}/thresholds/sales", headers=api.headers["priya"]).json()
    assert next(d for d in reset["domains"] if d["domain"] == "sales")["overridden"] == []
