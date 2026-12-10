"""Admin, skills (P9.9): the registry's versions, their eval scores, and promote, roll back
and withdraw over HTTP, for admins only; the API's skill slots follow each change."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.container import Container, build_container
from app.factory import create_app
from harness.config import Settings
from harness.core import Principal, PrincipalKind, Role
from harness.observability import Telemetry
from testkit.sessions import session_headers_now

SKILL = "root-cause-analysis"
ADMIN = Principal(
    subject_id="u-root", kind=PrincipalKind.USER, display_name="Root", roles=frozenset({Role.ADMIN})
)
ANALYST = ADMIN.model_copy(update={"subject_id": "u-asha", "roles": frozenset({Role.ANALYST})})


@pytest.fixture
def container(settings: Settings, telemetry: Telemetry) -> Container:
    return build_container(settings, telemetry=telemetry)


@pytest.fixture
def client(container: Container) -> Iterator[TestClient]:
    with TestClient(create_app(container=container)) as client:  # start-up syncs SKILLS_DIR
        yield client


def _url(settings: Settings, *path: str) -> str:
    base = f"{settings.api.base_path}/{settings.api.version}{settings.routes.admin}/skills"
    return "/".join([base, *path])


def _headers(container: Container, who: Principal = ADMIN) -> dict[str, str]:
    return session_headers_now(container, who)


def _register(
    client: TestClient, container: Container, version: str, scores: dict[str, float]
) -> None:
    """A new version of the skill, as a candidate with eval scores."""
    original = (Path(container.settings.skills.dir) / SKILL / "SKILL.md").read_text()
    raw = original.replace('version: "1.0.0"', f'version: "{version}"').replace(
        "# Root cause analysis", f"# Root cause analysis (v{version})"
    )
    registry = container.skills_registry

    async def add() -> None:
        await registry.register(raw.encode("utf-8"), by="u-root")
        if scores:
            await registry.record_eval(SKILL, version, scores, run=f"agents-{version}", by="u-root")

    client.portal.call(add)  # type: ignore[union-attr]


def _skill(view: dict[str, Any]) -> dict[str, Any]:
    return next(s for s in view["skills"] if s["name"] == SKILL)


def test_skills_are_for_admins(
    client: TestClient, container: Container, settings: Settings
) -> None:
    assert client.get(_url(settings)).status_code == 401
    assert client.get(_url(settings), headers=_headers(container, ANALYST)).status_code == 403
    promote = _url(settings, SKILL, "promote")
    body = {"version": "1.0.0"}
    assert client.post(promote, json=body, headers=_headers(container, ANALYST)).status_code == 403


def test_the_registry_as_it_is(
    client: TestClient, container: Container, settings: Settings
) -> None:
    view = client.get(_url(settings), headers=_headers(container)).json()
    assert view["promote_metric"] == settings.skills.promote_metric
    assert view["promote_tolerance"] == settings.skills.promote_tolerance
    names = [s["name"] for s in view["skills"]]
    assert names == sorted(names)
    skill = _skill(view)
    assert (skill["active"], skill["in_use"]) == ("1.0.0", f"{SKILL}@1.0.0")
    (version,) = skill["versions"]
    assert version["status"] == "active"
    assert len(version["content_hash"]) == 64
    assert "content" not in version  # the text is read on its own
    text = client.get(_url(settings, SKILL, "1.0.0"), headers=_headers(container)).json()
    assert text["content"].startswith("---\nname: root-cause-analysis")
    missing = client.get(_url(settings, SKILL, "9.9.9"), headers=_headers(container))
    assert missing.status_code == 404


def test_promote_past_the_gate_then_roll_back(
    client: TestClient, container: Container, settings: Settings
) -> None:
    metric = settings.skills.promote_metric
    headers = _headers(container)
    _register(client, container, "1.1.0", {metric: 0.9})
    view = client.get(_url(settings), headers=headers).json()
    assert [v["version"] for v in _skill(view)["versions"]] == ["1.1.0", "1.0.0"]  # newest first
    assert _skill(view)["versions"][0]["status"] == "candidate"
    promoted = client.post(
        _url(settings, SKILL, "promote"),
        json={"version": "1.1.0", "note": "better"},
        headers=headers,
    )
    assert promoted.status_code == 200, promoted.text
    skill = _skill(promoted.json())
    assert (skill["active"], skill["in_use"]) == ("1.1.0", f"{SKILL}@1.1.0")  # the slot follows
    assert [v["status"] for v in skill["versions"]] == ["active", "retired"]
    assert container.skill_slots[SKILL].instructions.startswith("# Root cause analysis (v1.1.0)")

    back = client.post(
        _url(settings, SKILL, "rollback"), json={"note": "worse live"}, headers=headers
    )
    assert back.status_code == 200, back.text
    skill = _skill(back.json())
    assert (skill["active"], skill["in_use"]) == ("1.0.0", f"{SKILL}@1.0.0")
    assert [v["status"] for v in skill["versions"]] == ["rolled_back", "active"]
    again = client.post(_url(settings, SKILL, "rollback"), json={}, headers=headers)
    assert again.status_code == 409  # nothing earlier to go back to
    audit = container.stores.audit
    actions = [
        e.action
        for e in client.portal.call(lambda: audit.entries(action_prefix="skills.version."))  # type: ignore[union-attr]
    ]
    assert {"skills.version.promote", "skills.version.rollback"} <= set(actions)


def test_the_gate_holds_unless_forced_with_a_note(
    client: TestClient, container: Container, settings: Settings
) -> None:
    headers = _headers(container)
    promote = _url(settings, SKILL, "promote")
    _register(client, container, "1.2.0", {})
    refused = client.post(promote, json={"version": "1.2.0"}, headers=headers)
    assert refused.status_code == 409
    assert "no eval scores" in refused.json()["detail"]
    no_note = client.post(promote, json={"version": "1.2.0", "force": True}, headers=headers)
    assert no_note.status_code == 409
    forced = client.post(
        promote, json={"version": "1.2.0", "force": True, "note": "hotfix"}, headers=headers
    )
    assert forced.status_code == 200, forced.text
    assert _skill(forced.json())["active"] == "1.2.0"


def test_a_candidate_is_withdrawn(
    client: TestClient, container: Container, settings: Settings
) -> None:
    headers = _headers(container)
    _register(client, container, "1.3.0", {settings.skills.promote_metric: 0.5})
    withdraw = _url(settings, SKILL, "withdraw")
    done = client.post(withdraw, json={"version": "1.3.0", "note": "dropped"}, headers=headers)
    assert done.status_code == 200, done.text
    assert _skill(done.json())["versions"][0]["status"] == "withdrawn"
    active = client.post(withdraw, json={"version": "1.0.0"}, headers=headers)
    assert active.status_code == 409  # only a candidate is withdrawn
    later = client.post(
        _url(settings, SKILL, "promote"), json={"version": "1.3.0"}, headers=headers
    )
    assert later.status_code == 409
