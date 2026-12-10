"""Auth over HTTP, as the runbook's contracts give it: GET /config, POST /sessions (cookie and
X-Session-Id), GET and DELETE /session, the status codes, and admin reads."""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from fastapi.testclient import TestClient

from app.container import Container, build_container
from app.factory import create_app
from harness.config import Settings
from harness.core import FakeClock, InMemoryEnterpriseAuth
from harness.observability import Telemetry

AUTH = "/api/v1/auth"
OWNER = ("emp1", "pw-owner")
BOSE = ("emp2", "pw-bose")


@pytest.fixture
def container(settings: Settings, telemetry: Telemetry) -> Container:
    clock = FakeClock(datetime(2026, 12, 10, 9, 30, tzinfo=UTC))
    container = build_container(settings, telemetry=telemetry, clock=clock)
    enterprise = cast(InMemoryEnterpriseAuth, container.enterprise_auth)
    enterprise.add(*OWNER, ["clairvoyant-ai:appowner"], full_name="Asha Patil", city="Mumbai")
    enterprise.add(*BOSE, ["clairvoyant-ai:bose_analyst"], full_name="Ravi Kumar")
    enterprise.add("emp4", "pw-other", ["other-app:admin"])
    return container


@pytest.fixture
def client(container: Container) -> Iterator[TestClient]:
    with TestClient(create_app(container=container)) as client:
        yield client


def _login(client: TestClient, user: tuple[str, str]) -> dict[str, object]:
    response = client.post(f"{AUTH}/sessions", json={"userId": user[0], "password": user[1]})
    assert response.status_code == 201, response.text
    return cast(dict[str, object], response.json())


def test_config_needs_no_login(client: TestClient) -> None:
    assert client.get(f"{AUTH}/config").json() == {"enabled": True}


def test_login_answers_the_session_and_sets_an_httponly_cookie(
    client: TestClient, settings: Settings
) -> None:
    response = client.post(f"{AUTH}/sessions", json={"userId": "emp1", "password": "pw-owner"})
    assert response.status_code == 201
    body = response.json()
    assert body["user_id"] == "emp1"
    assert body["subject_id"].startswith("u:")
    assert body["full_name"] == "Asha Patil"
    assert body["city"] == "Mumbai"
    assert body["granted_by"] == "clairvoyant-ai:appowner"
    assert body["roles"] == [{"resource": "clairvoyant-ai", "userRoles": ["appowner"]}]
    assert body["admin"] is True
    assert "admin" in body["app_roles"]
    assert body["refresh_at"] > body["logged_in_at"]
    assert "token" not in response.text.replace("token_validity", "")
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{settings.auth.cookie_name}={body['session_id']};")
    assert "HttpOnly" in cookie
    assert "SameSite=strict" in cookie
    assert "Path=/api/v1" in cookie
    assert f"Max-Age={int(settings.auth.session_max_hours * 3600)}" in cookie
    assert response.headers["cache-control"] == "no-store"


def test_the_cookie_or_the_header_opens_the_session(client: TestClient) -> None:
    session_id = str(_login(client, BOSE)["session_id"])
    via_cookie = client.get(f"{AUTH}/session")
    assert via_cookie.status_code == 200
    assert via_cookie.json()["full_name"] == "Ravi Kumar"
    assert "session_id" not in via_cookie.json()
    client.cookies.clear()
    assert client.get(f"{AUTH}/session").status_code == 401
    via_header = client.get(f"{AUTH}/session", headers={"X-Session-Id": session_id})
    assert via_header.json()["app_roles"] == ["viewer"]
    assert via_header.json()["admin"] is False


@pytest.mark.parametrize(
    ("body", "status", "detail"),
    [
        ({"userId": "emp1", "password": "wrong"}, 401, "wrong user id or password"),
        ({"userId": "nobody", "password": "x"}, 401, "wrong user id or password"),
        ({"userId": "emp4", "password": "pw-other"}, 403, "none of the roles this app requires"),
        ({"userId": "", "password": "x"}, 422, None),
        ({"userId": "emp1", "password": "x" * 257}, 422, None),
        ({"email": "a@b.c", "password": "x"}, 422, None),
    ],
)
def test_refusals(
    client: TestClient, body: dict[str, str], status: int, detail: str | None
) -> None:
    response = client.post(f"{AUTH}/sessions", json=body)
    assert response.status_code == status
    if detail:
        assert detail in response.json()["detail"]
    assert "set-cookie" not in response.headers


def test_too_many_failures_get_429_with_retry_after(client: TestClient, settings: Settings) -> None:
    for _ in range(settings.auth.lockout_per_user):
        client.post(f"{AUTH}/sessions", json={"userId": "emp2", "password": "wrong"})
    locked = client.post(f"{AUTH}/sessions", json={"userId": "emp2", "password": "pw-bose"})
    assert locked.status_code == 429
    assert locked.headers["retry-after"] == str(settings.auth.lockout_window_s)


def test_an_unreachable_login_service_is_503(client: TestClient, container: Container) -> None:
    cast(InMemoryEnterpriseAuth, container.enterprise_auth).down = True
    response = client.post(f"{AUTH}/sessions", json={"userId": "emp1", "password": "pw-owner"})
    assert response.status_code == 503


def test_logout_clears_the_cookie_and_ends_the_session(
    client: TestClient, container: Container
) -> None:
    session_id = str(_login(client, BOSE)["session_id"])
    response = client.delete(f"{AUTH}/session")
    assert response.status_code == 204
    assert (
        "Max-Age=0" in response.headers["set-cookie"]
        or "expires=" in response.headers["set-cookie"].lower()
    )
    assert "logout" in cast(InMemoryEnterpriseAuth, container.enterprise_auth).calls
    assert client.get(f"{AUTH}/session", headers={"X-Session-Id": session_id}).status_code == 401
    assert client.delete(f"{AUTH}/session").status_code == 204  # idempotent


def test_a_session_the_enterprise_service_ended_is_401_after_the_period(
    client: TestClient, container: Container
) -> None:
    _login(client, BOSE)
    cast(InMemoryEnterpriseAuth, container.enterprise_auth).end("emp2")
    cast(FakeClock, container.clock).advance(timedelta(hours=2))
    assert client.get(f"{AUTH}/session").status_code == 401


def test_people_and_role_mappings_are_admin_only(client: TestClient) -> None:
    bose = {"X-Session-Id": str(_login(client, BOSE)["session_id"])}
    owner = {"X-Session-Id": str(_login(client, OWNER)["session_id"])}
    assert client.get(f"{AUTH}/users", headers=bose).status_code == 403
    people = client.get(f"{AUTH}/users", headers=owner).json()
    assert sorted(p["display_name"] for p in people) == ["Asha Patil", "Ravi Kumar"]
    assert all(p["user_id"].startswith("u:") for p in people)
    assert client.get(f"{AUTH}/role-mappings", headers=bose).status_code == 403
    changed = client.put(
        f"{AUTH}/role-mappings/viewer", json={"db_role": "harness_viewer"}, headers=owner
    )
    assert changed.json()["mappings"] == {"viewer": "harness_viewer"}
    assert client.get(f"{AUTH}/session", headers=bose).json()["db_role"] == "harness_viewer"


def test_nobody_can_be_created_or_given_a_password_here(client: TestClient) -> None:
    owner = {"X-Session-Id": str(_login(client, OWNER)["session_id"])}
    for method, path in (
        ("POST", "/users"),
        ("PATCH", "/users/u:x"),
        ("POST", "/users/u:x/password"),
        ("POST", "/password"),
        ("POST", "/login"),
        ("POST", "/refresh"),
        ("GET", "/me"),
    ):
        assert client.request(method, f"{AUTH}{path}", headers=owner, json={}).status_code in {
            404,
            405,
        }, path


def test_the_api_needs_a_session(client: TestClient) -> None:
    assert client.get("/api/v1/admin/policy").status_code == 401
    garbage = client.get("/api/v1/admin/policy", headers={"X-Session-Id": "not-a-session"})
    assert garbage.status_code == 401
    assert garbage.json()["detail"] == "not logged in or the session ended"
