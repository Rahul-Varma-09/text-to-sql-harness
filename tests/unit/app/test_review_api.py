"""The review queue over HTTP: who may review, the ranked page, one item, bulk decisions with
version checks, and the reviewer recorded as the author."""

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.container import Container, build_container
from app.factory import create_app
from harness.config import Settings
from harness.core import ArtifactDraft, ArtifactStatus, CatalogSource, EvidenceItem, Role
from harness.observability import Telemetry

NOW = datetime(2026, 12, 1, tzinfo=UTC)


@pytest.fixture
def container(settings: Settings, telemetry: Telemetry) -> Container:
    return build_container(settings, telemetry=telemetry)


@pytest.fixture
def client(container: Container) -> Iterator[TestClient]:
    with TestClient(create_app(container=container)) as client:
        yield client


@pytest.fixture
def review_path(settings: Settings) -> str:
    return f"{settings.api.base_path}/{settings.api.version}{settings.routes.review}"


async def _token(container: Container, role: Role) -> dict[str, str]:
    email = f"{role.value}@example.in"
    await container.auth.create_user(
        email=email,
        display_name="X",
        password="correct horse battery",
        roles=frozenset({role}),
        domains=frozenset({"operations"}) if role is Role.DOMAIN_HEAD else frozenset(),
    )
    pair = await container.auth.login(email, "correct horse battery", client=email)
    return {"Authorization": f"Bearer {pair.access_token}"}


async def _seed(container: Container) -> dict[str, str]:
    catalog = container.stores.catalog
    await catalog.upsert_source(
        CatalogSource(
            source_id="dw_ch", engine="memory", display_name="W", created_at=NOW, updated_at=NOW
        )
    )
    ids = {}
    for subject, confidence, impact in (("fc join", 0.8, 60.0), ("trip join", 0.75, 52.0)):
        saved = await catalog.save_artifact(
            ArtifactDraft(
                source_id="dw_ch",
                kind="relationship",
                subject=subject,
                payload={"join": subject},
                status=ArtifactStatus.REVIEW,
                confidence=confidence,
                impact=impact,
                updated_by="rules:relationships",
                reason="tier: review",
            ),
            [EvidenceItem(kind="name_match", score=0.6, details={}, observed_at=NOW)],
            NOW,
        )
        ids[subject] = saved.artifact_id
    return ids


async def test_only_stewards_domain_heads_and_admins(
    client: TestClient, container: Container, review_path: str
) -> None:
    assert client.get(review_path).status_code == 401
    for role in (Role.VIEWER, Role.ANALYST, Role.DATA_ENGINEER):
        assert client.get(review_path, headers=await _token(container, role)).status_code == 403
    for role in (Role.DATA_STEWARD, Role.DOMAIN_HEAD, Role.ADMIN):
        assert client.get(review_path, headers=await _token(container, role)).status_code == 200


async def test_rank_inspect_and_decide(
    client: TestClient, container: Container, review_path: str
) -> None:
    ids = await _seed(container)
    headers = await _token(container, Role.DATA_STEWARD)
    page = client.get(review_path, headers=headers).json()
    assert page["total"] == 2
    assert [(i["subject"], i["priority"]) for i in page["items"]] == [
        ("trip join", 13.0),
        ("fc join", 12.0),
    ]
    one = client.get(f"{review_path}/{ids['fc join']}", headers=headers).json()
    assert (one["reason"], one["evidence"][0]["kind"], one["diff"]) == (
        "tier: review",
        "name_match",
        None,
    )
    assert client.get(f"{review_path}/nope", headers=headers).status_code == 404

    decided = client.post(
        f"{review_path}/decisions",
        headers=headers,
        json={
            "decision": "approve",
            "note": "matches the FC list",
            "items": [
                {"artifact_id": ids["fc join"], "version": 1},
                {"artifact_id": ids["trip join"], "version": 7},  # not the version shown
            ],
        },
    )
    assert decided.status_code == 200
    assert [(r["outcome"], r["status"]) for r in decided.json()] == [
        ("decided", "approved"),
        ("conflict", "review"),
    ]
    approved = await container.stores.catalog.get_artifact(ids["fc join"])
    assert approved is not None
    me = client.get(f"{settings_prefix(review_path)}/auth/me", headers=headers).json()
    assert approved.updated_by == f"user:{me['user_id']}"
    assert [i["subject"] for i in client.get(review_path, headers=headers).json()["items"]] == [
        "trip join"
    ]


async def test_decisions_are_validated(
    client: TestClient, container: Container, review_path: str
) -> None:
    headers = await _token(container, Role.ADMIN)
    for body in (
        {"decision": "approve", "items": []},
        {"decision": "maybe", "items": [{"artifact_id": "a", "version": 1}]},
        {"decision": "approve", "items": [{"artifact_id": "a", "version": 0}]},
        {"decision": "approve", "items": [{"artifact_id": "a", "version": 1}], "extra": 1},
    ):
        assert (
            client.post(f"{review_path}/decisions", headers=headers, json=body).status_code == 422
        )
    assert client.get(review_path, headers=headers, params={"limit": 0}).status_code == 422


def settings_prefix(review_path: str) -> str:
    """The API prefix, from the review route (``<prefix><ROUTE_REVIEW>``)."""
    return review_path.rsplit("/", 1)[0]


async def test_calibration_report(
    client: TestClient, container: Container, review_path: str
) -> None:
    await _seed(container)
    headers = await _token(container, Role.DATA_STEWARD)
    report = client.get(
        f"{review_path}/calibration", headers=headers, params={"source_id": "dw_ch"}
    )
    assert report.status_code == 200
    body = report.json()
    assert (body["decisions"], body["conf_high"]["changed"]) == (0, False)
    assert body["conf_high"]["why"].startswith("keep: only 0 decisions")
    missing = client.get(
        f"{review_path}/calibration", headers=headers, params={"source_id": "nope"}
    )
    assert missing.status_code == 404
    viewer = await _token(container, Role.VIEWER)
    assert (
        client.get(
            f"{review_path}/calibration", headers=viewer, params={"source_id": "dw_ch"}
        ).status_code
        == 403
    )
