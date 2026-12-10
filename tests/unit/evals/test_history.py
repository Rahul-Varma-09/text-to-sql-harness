"""Eval run history (P10.8): reports read from EVAL_REPORT_DIR, compared run to run, served
to analysts and admins at ROUTE_EVALS."""

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.container import build_container
from app.factory import create_app
from harness.config import Settings
from harness.core import NotFoundError, Principal, PrincipalKind, Role
from harness.evals import ReportHistory
from harness.observability import Telemetry
from testkit.sessions import session_headers_now

GOLDEN_SUMMARY = {
    "cases": 3,
    "ran": 3,
    "skipped": 0,
    "accuracy": {"correct": 2, "total": 3},
    "cost_total": "0.0123",
    "tokens_per_answer": 1000.0,
}


def _case(id_: str, correct: bool, reason: str = "") -> dict[str, Any]:
    return {
        "id": id_,
        "question": f"question {id_}",
        "tags": ["orders"],
        "expected": "answered",
        "outcome": "answered" if correct else "clarify",
        "lane": "L1",
        "correct": correct,
        "reason": reason,
        "input_tokens": 900,
        "output_tokens": 100,
        "cost": "0.001",
        "latency_ms": 800,
        "skipped": False,
    }


def _golden(directory: Path, stamp: str, cases: list[dict[str, Any]], mode: str = "replay") -> str:
    run_id = f"clickhouse_v1-{mode}-{stamp}"
    started = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}T{stamp[9:11]}:{stamp[11:13]}:00Z"
    correct = sum(c["correct"] for c in cases)
    report = {
        "run": {
            "set_name": "clickhouse_v1",
            "engine": "clickhouse",
            "mode": mode,
            "started_at": started,
            "finished_at": started,
            "cases": cases,
            "skills": [
                {"skill": "query-ir-generation", "version": "1.2.0", "cases": 3, "correct": 2}
            ],
        },
        "summary": {**GOLDEN_SUMMARY, "accuracy": {"correct": correct, "total": len(cases)}},
    }
    (directory / f"{run_id}.json").write_text(json.dumps(report))
    (directory / f"{run_id}.md").write_text("# report")
    return run_id


def _agents(directory: Path) -> str:
    run_id = "agents_v1-replay-20261209T065834Z"
    report = {
        "run": {
            "set_name": "agents_v1",
            "mode": "replay",
            "started_at": "2026-12-09T06:58:34Z",
            "finished_at": "2026-12-09T06:59:00Z",
            "cases": [
                {
                    "id": "ag-001",
                    "agent": "analyst",
                    "task": "Why did orders drop?",
                    "tags": ["l3"],
                    "status": "answered",
                    "lane": "L3",
                    "passed": False,
                    "checks": [
                        {"name": "status", "ok": True, "detail": "answered"},
                        {"name": "must_call", "ok": False, "detail": "insights.explain_change"},
                    ],
                }
            ],
        },
        "summary": {
            "cases": 1,
            "ran": 1,
            "skipped": 0,
            "passed": {"correct": 0, "total": 1},
            "billed_total": "0",
            "cost": {"tokens_per_answer": 13524.0},
        },
    }
    (directory / f"{run_id}.json").write_text(json.dumps(report))
    return run_id


@pytest.fixture
def reports(tmp_path: Path) -> Path:
    _golden(
        tmp_path,
        "20261203T105506Z",
        [
            _case("ch-001", True),
            _case("ch-002", True),
            _case("ch-003", False, "25 rows, expected 5"),
        ],
    )
    _golden(
        tmp_path,
        "20261210T064223Z",
        [
            _case("ch-001", True),
            _case("ch-002", False, "ended clarify, expected answered"),
            _case("ch-003", True),
        ],
    )
    _golden(tmp_path, "20261209T060000Z", [_case("ch-001", False)], mode="record")
    _agents(tmp_path)
    (tmp_path / "notes.json").write_text("{}")  # not a report name: never read
    (tmp_path / "clickhouse_v1-live-20261201T000000Z.json").write_text("{broken")
    return tmp_path


def test_runs_are_listed_newest_first_and_compared_with_the_run_before(reports: Path) -> None:
    runs = ReportHistory(reports).runs()
    assert [(r.id, r.kind) for r in runs] == [
        ("clickhouse_v1-replay-20261210T064223Z", "golden"),
        ("agents_v1-replay-20261209T065834Z", "agents"),
        ("clickhouse_v1-record-20261209T060000Z", "golden"),
        ("clickhouse_v1-replay-20261203T105506Z", "golden"),
    ]  # the broken report is left out
    latest, agents, record, first = runs
    assert (latest.previous, latest.regressed, latest.fixed) == (first.id, 1, 1)
    assert (latest.correct, latest.total, str(latest.cost)) == (2, 3, "0.0123")
    assert record.previous is None  # another mode is another series
    assert (first.previous, agents.correct, agents.total) == (None, 0, 1)
    assert agents.tokens_per_answer == 13524.0


def test_a_run_holds_its_cases_and_what_changed(reports: Path) -> None:
    history = ReportHistory(reports)
    detail = history.run("clickhouse_v1-replay-20261210T064223Z")
    assert [(c.id, c.change, c.reason) for c in detail.changes] == [
        ("ch-002", "regressed", "ended clarify, expected answered"),  # why it is wrong now
        ("ch-003", "fixed", "25 rows, expected 5"),  # why it was wrong before
    ]
    assert [c.tokens for c in detail.cases] == [1000, 1000, 1000]
    assert detail.skills[0]["skill"] == "query-ir-generation"
    agent = history.run("agents_v1-replay-20261209T065834Z").cases[0]
    assert (agent.question, agent.expected, agent.correct) == (
        "Why did orders drop?",
        "analyst",
        False,
    )
    assert agent.reason == "must_call: insights.explain_change"
    for missing in ("clickhouse_v1-replay-20200101T000000Z", "../../etc/passwd", "notes"):
        with pytest.raises(NotFoundError):
            history.run(missing)


def test_a_changed_report_is_read_again(reports: Path) -> None:
    history = ReportHistory(reports)
    assert history.runs()[0].correct == 2
    _golden(
        reports,
        "20261210T064223Z",
        [_case("ch-001", True), _case("ch-002", True), _case("ch-003", True)],
    )
    path = reports / "clickhouse_v1-replay-20261210T064223Z.json"
    stat = path.stat()
    os.utime(path, (stat.st_atime, stat.st_mtime + 5))
    assert history.runs()[0].correct == 3
    assert ReportHistory(reports / "missing").runs() == []


USER = Principal(
    subject_id="u-asha",
    kind=PrincipalKind.USER,
    display_name="Asha",
    roles=frozenset({Role.ANALYST}),
)


@pytest.fixture
def client(
    settings: Settings, telemetry: Telemetry, reports: Path
) -> Iterator[tuple[TestClient, Any]]:
    settings = settings.model_copy(
        update={"evals": settings.evals.model_copy(update={"report_dir": str(reports)})}
    )
    container = build_container(settings, telemetry=telemetry)
    with TestClient(create_app(container=container)) as test_client:
        yield test_client, container


def _url(settings: Settings, *path: str) -> str:
    return "/".join(
        [f"{settings.api.base_path}/{settings.api.version}{settings.routes.evals}", *path]
    )


def test_analysts_and_admins_read_runs(settings: Settings, client: tuple[TestClient, Any]) -> None:
    test_client, container = client

    def headers(who: Principal) -> dict[str, str]:
        return session_headers_now(container, who)

    listed = test_client.get(_url(settings, "runs"), headers=headers(USER))
    assert listed.status_code == 200
    assert listed.json()[0]["regressed"] == 1
    detail = test_client.get(
        _url(settings, "runs", "clickhouse_v1-replay-20261210T064223Z"), headers=headers(USER)
    )
    assert [c["change"] for c in detail.json()["changes"]] == ["regressed", "fixed"]
    assert test_client.get(_url(settings, "runs", "nope"), headers=headers(USER)).status_code == 404
    viewer = USER.model_copy(update={"roles": frozenset({Role.VIEWER})})
    assert test_client.get(_url(settings, "runs"), headers=headers(viewer)).status_code == 403
    assert test_client.get(_url(settings, "runs")).status_code == 401
