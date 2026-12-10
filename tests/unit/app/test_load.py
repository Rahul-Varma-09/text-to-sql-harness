"""P10.5 the load runner, in process on the scripted ask lab: concurrent users through the real
ask endpoint, latency and outcomes measured, the run's own spend read from the cost report,
every threshold judged; and the shipped release profile is valid and asks golden questions."""

from pathlib import Path

import httpx
import pytest
import yaml

from app.factory import create_app
from app.load import DEFAULT_PROFILE, LoadProfile, LoadReport, load_profile, run_load
from harness.config import Settings
from harness.observability import Telemetry
from testkit.asklab import Lab

REPO_ROOT = Path(__file__).resolve().parents[3]


def _profile(**thresholds: object) -> LoadProfile:
    limits = {
        "p50_ms": 5000,
        "p95_ms": 5000,
        "max_error_rate": 0.0,
        "min_answered_rate": 0.5,
        "min_rps": 0.1,
        "max_cost_per_answer": "0.05",
        **thresholds,
    }
    return LoadProfile.model_validate(
        {
            "name": "unit",
            "users": 3,
            "requests_per_user": 2,
            "think_time_ms": 0,
            "timeout_s": 10,
            "principal": {"roles": ["analyst"], "db_role": "harness_ro"},
            "questions": ["shipments by channel", "write me a poem"],
            "thresholds": limits,
        }
    )


@pytest.fixture
def lab(settings: Settings, telemetry: Telemetry) -> Lab:
    return Lab(settings, telemetry)


async def _run(lab: Lab, profile: LoadProfile) -> LoadReport:
    app = create_app(container=lab.container)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://load.test") as client:
        return await run_load(
            profile,
            lab.container.settings,
            client=client,
            issue=lab.container.auth.issue,
            cost_settle_s=0,
        )


async def test_a_profile_runs_and_is_judged(lab: Lab) -> None:
    report = await _run(lab, _profile())
    assert report.requests == 6
    assert report.outcomes == {"answered": 3, "out_of_scope": 3}
    assert report.errors == {}
    assert report.answered_rate == 0.5
    assert report.p95_ms >= report.p50_ms > 0
    assert report.billed_cost == 0  # the lab's model is scripted: nothing billed
    assert [c.name for c in report.checks] == [
        "p50 latency",
        "p95 latency",
        "error rate",
        "answered rate",
        "throughput",
        "cost per answer",
    ]
    assert report.passed


async def test_a_missed_threshold_fails_the_run(lab: Lab) -> None:
    report = await _run(lab, _profile(min_answered_rate=0.9, p50_ms=1))
    failed = {c.name for c in report.checks if not c.passed}
    assert failed == {"answered rate", "p50 latency"}
    assert not report.passed


def test_the_release_profile_asks_golden_questions() -> None:
    profile = load_profile(REPO_ROOT / DEFAULT_PROFILE)
    golden = yaml.safe_load((REPO_ROOT / "evals/golden/clickhouse_v1.yaml").read_text())
    asked = {c["question"] for c in golden["cases"]}
    assert set(profile.questions) <= asked
    assert profile.thresholds.max_error_rate <= 0.01
