"""P10.7 the canary check: the canary profile runs against the serving build and the new one at
once (in process, on the scripted ask lab); a canary as good as the serving build is promoted,
one that errors, answers less, is slower or costs more is rolled back. The shipped canary
profile is valid and asks golden questions."""

from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import yaml

from app.canary import (
    DEFAULT_CANARY_PROFILE,
    CanaryLimits,
    CanaryProfile,
    compare,
    decide,
    load_canary_profile,
    run_canary,
)
from app.factory import create_app
from app.load import LoadReport
from harness.config import Settings
from harness.observability import Telemetry
from testkit.asklab import Lab

REPO_ROOT = Path(__file__).resolve().parents[3]
LIMITS = CanaryLimits(
    max_error_rate_increase=0.0, max_answered_rate_drop=0.05, max_p95_ratio=1.3, max_cost_ratio=1.25
)


def _report(**overrides: Any) -> LoadReport:
    base: dict[str, Any] = {
        "profile": "canary",
        "run_id": "r",
        "started_at": "2026-12-09T00:00:00Z",
        "duration_s": 10.0,
        "requests": 18,
        "rps": 1.8,
        "p50_ms": 1000.0,
        "p95_ms": 2000.0,
        "p99_ms": 2500.0,
        "max_ms": 2600.0,
        "outcomes": {"answered": 18},
        "errors": {},
        "error_rate": 0.0,
        "answered_rate": 1.0,
        "billed_cost": Decimal("0.018"),
        "list_cost": Decimal("0.018"),
        "cost_per_answer": Decimal("0.001"),
        "checks": (),
    }
    return LoadReport.model_validate(base | overrides)


def _failed(stable: LoadReport, canary: LoadReport) -> set[str]:
    return {c.name for c in compare(stable, canary, LIMITS) if not c.passed}


def test_a_canary_as_good_as_stable_passes_every_comparison() -> None:
    assert _failed(_report(), _report(p95_ms=2400.0, cost_per_answer=Decimal("0.00124"))) == set()


def test_a_worse_canary_fails_each_comparison() -> None:
    stable = _report()
    assert _failed(stable, _report(error_rate=0.05)) == {"error rate against stable"}
    assert _failed(stable, _report(answered_rate=0.9)) == {"answered rate against stable"}
    assert _failed(stable, _report(p95_ms=3000.0)) == {"p95 latency against stable"}
    assert _failed(stable, _report(cost_per_answer=Decimal("0.0013"))) == {
        "cost per answer against stable"
    }
    assert _failed(stable, _report(cost_per_answer=None)) == {"cost per answer against stable"}


def test_cost_is_not_compared_when_stable_billed_nothing() -> None:
    checks = compare(_report(cost_per_answer=Decimal(0)), _report(), LIMITS)
    assert "cost per answer against stable" not in {c.name for c in checks}


def test_the_canary_own_thresholds_count_too() -> None:
    own_fail = _report(
        checks=({"name": "p95 latency", "limit": "<= 1", "actual": "2000", "passed": False},)
    )
    checks = decide(_report(), own_fail, LIMITS)
    assert [c.name for c in checks if not c.passed] == ["canary p95 latency"]


def _profile() -> CanaryProfile:
    return CanaryProfile.model_validate(
        {
            "name": "canary-unit",
            "users": 2,
            "requests_per_user": 2,
            "think_time_ms": 0,
            "timeout_s": 10,
            "principal": {"roles": ["analyst"], "db_role": "harness_ro"},
            "questions": ["shipments by channel"],
            "thresholds": {
                "p50_ms": 5000,
                "p95_ms": 5000,
                "max_error_rate": 0.0,
                "min_answered_rate": 0.9,
                "min_rps": 0.1,
                "max_cost_per_answer": 0,
            },
            "compare": {
                "max_error_rate_increase": 0.0,
                "max_answered_rate_drop": 0.05,
                # in process the latencies are a few milliseconds: a ratio is noise
                "max_p95_ratio": 1000,
                "max_cost_ratio": 1.25,
            },
        }
    )


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t2s.test")


async def test_a_healthy_canary_is_promoted(settings: Settings, telemetry: Telemetry) -> None:
    stable_lab, canary_lab = Lab(settings, telemetry), Lab(settings, telemetry)
    async with (
        _client(create_app(container=stable_lab.container)) as stable,
        _client(create_app(container=canary_lab.container)) as canary,
    ):
        report = await run_canary(
            _profile(),
            settings,
            stable=stable,
            canary=canary,
            stable_issue=stable_lab.container.auth.issue,
            canary_issue=canary_lab.container.auth.issue,
            cost_settle_s=0,
        )
    assert report.stable.requests == report.canary.requests == 4
    assert report.decision == "promote", [c for c in report.checks if not c.passed]


async def test_a_failing_canary_is_rolled_back(settings: Settings, telemetry: Telemetry) -> None:
    async def broken(scope: Any, receive: Any, send: Any) -> None:
        await send({"type": "http.response.start", "status": 500, "headers": []})
        await send({"type": "http.response.body", "body": b"boom"})

    lab = Lab(settings, telemetry)
    async with _client(create_app(container=lab.container)) as stable, _client(broken) as canary:
        report = await run_canary(
            _profile(),
            settings,
            stable=stable,
            canary=canary,
            stable_issue=lab.container.auth.issue,
            canary_issue=lab.container.auth.issue,
            cost_settle_s=0,
        )
    assert report.canary.errors == {"http 500": 4}
    assert report.decision == "roll back"
    failed = {c.name for c in report.checks if not c.passed}
    assert {"canary error rate", "error rate against stable"} <= failed


def test_the_shipped_canary_profile_asks_golden_questions() -> None:
    profile = load_canary_profile(REPO_ROOT / DEFAULT_CANARY_PROFILE)
    golden = yaml.safe_load((REPO_ROOT / "evals/golden/clickhouse_v1.yaml").read_text())
    assert set(profile.questions) <= {c["question"] for c in golden["cases"]}
    assert profile.compare.max_error_rate_increase <= 0.01
    assert profile.users <= 4  # it runs beside real users
