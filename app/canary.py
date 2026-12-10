"""The canary check (P10.7): ``python -m app.canary`` decides whether a new build, deployed beside
the one serving users, is promoted or rolled back.

    make canary STABLE_URL=https://t2s.internal CANARY_URL=https://t2s-canary.internal

It runs the canary profile (``tests/load/canary.yaml``: a light load profile plus a ``compare``
block) against both deployments at the same time, so both see the same warehouse, cache and
model conditions, with the load runner (``app.load``): latency, outcomes, errors and cost per
answer on each. The canary is promoted when it passes the profile's own thresholds and is no
worse than the stable build by more than ``compare`` allows: error rate up, answered rate down,
p95 latency and cost per answer as a ratio of the stable build's. Exit 0 = promote, 1 = roll
back; the report is written under ``.cache/load/``.

How traffic reaches the canary (a share of users, a header, a second hostname) is the
platform's; this check is the decision. Both deployments must share the settings' signing key
(the runner signs its own tokens, as ``make load`` does) and run with the same database role.
The runbook (``docs/runbook/release.md``) gives the whole rollout."""

import argparse
import asyncio
import sys
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import httpx
import yaml
from pydantic import Field, PositiveFloat

from app.container import build_container
from app.load import REPORT_DIR, Check, LoadProfile, LoadReport, SessionIssuer, run_load
from harness.config import Settings, load_settings
from harness.core import CoreModel

DEFAULT_CANARY_PROFILE = Path("tests/load/canary.yaml")

Decision = Literal["promote", "roll back"]


class CanaryLimits(CoreModel):
    """How much worse than the stable build the canary may be."""

    max_error_rate_increase: float = Field(ge=0, le=1)
    """Error rate points above the stable build's (0.01 = one point)."""
    max_answered_rate_drop: float = Field(ge=0, le=1)
    max_p95_ratio: PositiveFloat
    """Canary p95 over stable p95."""
    max_cost_ratio: PositiveFloat
    """Canary cost per answer over stable's; not checked when the stable build billed nothing."""


class CanaryProfile(LoadProfile):
    compare: CanaryLimits


class CanaryReport(CoreModel):
    started_at: datetime
    stable: LoadReport
    canary: LoadReport
    checks: tuple[Check, ...]
    """The canary's own thresholds (prefixed ``canary``), then the comparisons."""
    decision: Decision


def load_canary_profile(path: Path) -> CanaryProfile:
    return CanaryProfile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def compare(stable: LoadReport, canary: LoadReport, limits: CanaryLimits) -> tuple[Check, ...]:
    error_up = canary.error_rate - stable.error_rate
    answered_down = stable.answered_rate - canary.answered_rate
    checks = [
        Check(
            name="error rate against stable",
            limit=f"<= +{limits.max_error_rate_increase:.2%}",
            actual=f"{error_up:+.2%} ({stable.error_rate:.2%} -> {canary.error_rate:.2%})",
            passed=error_up <= limits.max_error_rate_increase,
        ),
        Check(
            name="answered rate against stable",
            limit=f"<= -{limits.max_answered_rate_drop:.2%}",
            actual=f"{-answered_down:+.2%} "
            f"({stable.answered_rate:.2%} -> {canary.answered_rate:.2%})",
            passed=answered_down <= limits.max_answered_rate_drop,
        ),
    ]
    if stable.p95_ms > 0:
        ratio = canary.p95_ms / stable.p95_ms
        checks.append(
            Check(
                name="p95 latency against stable",
                limit=f"<= x{limits.max_p95_ratio}",
                actual=f"x{ratio:.2f} ({stable.p95_ms} -> {canary.p95_ms} ms)",
                passed=ratio <= limits.max_p95_ratio,
            )
        )
    stable_cost, canary_cost = stable.cost_per_answer, canary.cost_per_answer
    if stable_cost:
        cost_ratio = None if canary_cost is None else float(canary_cost / stable_cost)
        checks.append(
            Check(
                name="cost per answer against stable",
                limit=f"<= x{limits.max_cost_ratio}",
                actual="unknown"
                if cost_ratio is None
                else f"x{cost_ratio:.2f} ({stable_cost} -> {canary_cost})",
                passed=cost_ratio is not None and cost_ratio <= limits.max_cost_ratio,
            )
        )
    return tuple(checks)


def decide(stable: LoadReport, canary: LoadReport, limits: CanaryLimits) -> tuple[Check, ...]:
    own = tuple(c.model_copy(update={"name": f"canary {c.name}"}) for c in canary.checks)
    return own + compare(stable, canary, limits)


async def run_canary(
    profile: CanaryProfile,
    settings: Settings,
    *,
    stable: httpx.AsyncClient,
    canary: httpx.AsyncClient,
    stable_issue: SessionIssuer,
    canary_issue: SessionIssuer,
    cost_settle_s: float = 1.0,
) -> CanaryReport:
    """``*_issue`` open sessions where each build reads them (one shared store in a real
    deployment, so the same issuer twice)."""
    started_at = datetime.now(UTC)
    stable_report, canary_report = await asyncio.gather(
        run_load(profile, settings, client=stable, issue=stable_issue, cost_settle_s=cost_settle_s),
        run_load(profile, settings, client=canary, issue=canary_issue, cost_settle_s=cost_settle_s),
    )
    checks = decide(stable_report, canary_report, profile.compare)
    return CanaryReport(
        started_at=started_at,
        stable=stable_report,
        canary=canary_report,
        checks=checks,
        decision="promote" if all(c.passed for c in checks) else "roll back",
    )


def _print(report: CanaryReport, written: Path) -> None:
    for side, run in (("stable", report.stable), ("canary", report.canary)):
        print(
            f"{side}: {run.requests} requests, p50 {run.p50_ms} ms, p95 {run.p95_ms} ms, "
            f"errors {run.error_rate:.2%}, answered {run.answered_rate:.2%}, "
            f"per answer {run.cost_per_answer}"
        )
    for check in report.checks:
        print(
            f"  {'PASS' if check.passed else 'FAIL'} {check.name}: {check.actual} "
            f"(limit {check.limit})"
        )
    print(f"decision: {report.decision.upper()}")
    print(f"report: {written}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--stable", required=True, help="the serving build's base URL")
    parser.add_argument("--canary", required=True, help="the new build's base URL")
    parser.add_argument("--profile", type=Path, default=DEFAULT_CANARY_PROFILE)
    args = parser.parse_args(argv)
    settings = load_settings()
    profile = load_canary_profile(args.profile)

    async def go() -> CanaryReport:
        limits = httpx.Limits(max_connections=profile.users * 2)
        async with (
            httpx.AsyncClient(
                base_url=args.stable, timeout=profile.timeout_s, limits=limits
            ) as stable,
            httpx.AsyncClient(
                base_url=args.canary, timeout=profile.timeout_s, limits=limits
            ) as canary,
        ):
            container = build_container(settings)
            await container.stores.open()  # the session store both builds share (META_DB)
            try:
                issue = container.auth.issue
                return await run_canary(
                    profile,
                    settings,
                    stable=stable,
                    canary=canary,
                    stable_issue=issue,
                    canary_issue=issue,
                )
            finally:
                await container.close_stores()

    report = asyncio.run(go())
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    written = REPORT_DIR / f"{report.started_at:%Y%m%dT%H%M%S}-canary.json"
    written.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    _print(report, written)
    return 0 if report.decision == "promote" else 1


if __name__ == "__main__":
    sys.exit(main())
