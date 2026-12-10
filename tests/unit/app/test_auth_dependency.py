"""Session id (header or cookie) -> Principal, and role checks, through real HTTP requests."""

from collections.abc import Iterator
from typing import Annotated

import pytest
from fastapi import APIRouter, Depends
from fastapi.testclient import TestClient

from app.container import Container, build_container
from app.dependencies import CurrentPrincipal, require_roles
from app.factory import create_app
from harness.config import Settings
from harness.core import Principal, PrincipalKind, Role
from harness.observability import Telemetry
from testkit.sessions import session_headers_now

VIEWER = Principal(
    subject_id="u-1",
    kind=PrincipalKind.USER,
    display_name="Asha",
    roles=frozenset({Role.VIEWER}),
    db_role="sales_reader",
)
ADMIN = VIEWER.model_copy(update={"subject_id": "u-2", "roles": frozenset({Role.ADMIN})})

probe = APIRouter()


@probe.get("/whoami")
async def whoami(principal: CurrentPrincipal) -> dict[str, object]:
    return {"subject_id": principal.subject_id, "db_role": principal.db_role}


@probe.get("/admin-only")
async def admin_only(
    principal: Annotated[Principal, Depends(require_roles(Role.ADMIN, Role.APPROVER))],
) -> dict[str, str]:
    return {"subject_id": principal.subject_id}


@pytest.fixture
def container(settings: Settings, telemetry: Telemetry) -> Container:
    return build_container(settings, telemetry=telemetry)


@pytest.fixture
def client(container: Container) -> Iterator[TestClient]:
    app = create_app(container=container)
    app.include_router(probe, prefix="/probe")
    with TestClient(app) as client:
        yield client


def _bearer(container: Container, principal: Principal) -> dict[str, str]:
    return session_headers_now(container, principal)


def test_a_session_gives_the_principal(client: TestClient, container: Container) -> None:
    response = client.get("/probe/whoami", headers=_bearer(container, VIEWER))
    assert response.status_code == 200
    assert response.json() == {"subject_id": "u-1", "db_role": "sales_reader"}


def test_the_session_cookie_works_too(
    client: TestClient, container: Container, settings: Settings
) -> None:
    session_id = _bearer(container, VIEWER)["X-Session-Id"]
    client.cookies.set(settings.auth.cookie_name, session_id)
    assert client.get("/probe/whoami").json()["subject_id"] == "u-1"


@pytest.mark.parametrize(
    "headers",
    [{}, {"X-Session-Id": "not-a-session"}, {"Authorization": "Bearer x.y.z"}],
    ids=["missing", "garbage", "bearer"],
)
def test_requests_without_a_session_get_401(client: TestClient, headers: dict[str, str]) -> None:
    response = client.get("/probe/whoami", headers=headers)
    assert response.status_code == 401
    assert response.json() == {"detail": "not logged in or the session ended"}


def test_role_check(client: TestClient, container: Container) -> None:
    assert client.get("/probe/admin-only", headers=_bearer(container, VIEWER)).status_code == 403
    allowed = client.get("/probe/admin-only", headers=_bearer(container, ADMIN))
    assert allowed.status_code == 200
    assert client.get("/probe/admin-only").status_code == 401


def test_require_roles_needs_a_role() -> None:
    with pytest.raises(ValueError, match="at least one role"):
        require_roles()


def test_public_endpoints_need_no_session(client: TestClient) -> None:
    assert client.get("/api/v1/health").status_code == 200
    assert client.get("/api/v1/config").status_code == 200
