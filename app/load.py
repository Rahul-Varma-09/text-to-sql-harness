"""The load test (P10.5): a profile of concurrent users asking questions through the real API,
measured and checked against the profile's thresholds. Run before every release (T4):

    make load                                   # tests/load/profile.yaml against API_HOST:API_PORT
    make load PROFILE=path.yaml BASE_URL=https://staging...

Each simulated user asks its share of the profile's questions one after another (with the
profile's think time between), all users at once, through ``POST <prefix>ROUTE_ASK``; a
question's latency is the time until its stream's ``done`` event. The runner authenticates
as a load-test principal of its own (``load-<run id>``, the profile's roles and database
role) through a session it opens directly in that environment's session store (META_DB,
which the API shares), sent as ``X-Session-Id``: run it only where you hold the store's
credentials, against that environment. With an admin session opened the same way it then
reads the run's own spend from the cost report (``ROUTE_ADMIN``/costs, P10.5).

The report (``LoadReport``) gives throughput, latency percentiles, outcomes, errors and the
cost per answered question, each threshold's verdict, and is written as JSON under
``.cache/load/``; the exit code is 1 when any threshold fails.
"""

import argparse
import asyncio
import json
import logging
import statistics
import sys
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import yaml
from pydantic import Field, PositiveInt

from app.container import build_container
from app.dependencies import SESSION_HEADER
from app.routers.admin import costs_path
from harness.config import Settings, load_settings
from harness.core import CoreModel, Principal, PrincipalKind, Role

log = logging.getLogger(__name__)

DEFAULT_PROFILE = Path("tests/load/profile.yaml")
REPORT_DIR = Path(".cache/load")
COST_SETTLE_S = 1.0
"""How long the runner waits for the last calls' costs to be kept before reading them."""


class LoadPrincipal(CoreModel):
    roles: frozenset[Role]
    db_role: str


class Thresholds(CoreModel):
    p50_ms: PositiveInt
    p95_ms: PositiveInt
    max_error_rate: float = Field(ge=0, le=1)
    """Requests that failed (HTTP error, broken stream, or the ``failed`` outcome)."""
    min_answered_rate: float = Field(ge=0, le=1)
    """Requests whose outcome is ``answered``."""
    min_rps: float = Field(ge=0)
    max_cost_per_answer: Decimal = Field(ge=0)
    """Billed spend of the run divided by its answered questions; 0 = not checked."""


class LoadProfile(CoreModel):
    name: str
    users: PositiveInt
    requests_per_user: PositiveInt
    think_time_ms: int = Field(ge=0)
    timeout_s: PositiveInt
    principal: LoadPrincipal
    questions: tuple[str, ...] = Field(min_length=1)
    thresholds: Thresholds


class Check(CoreModel):
    name: str
    limit: str
    actual: str
    passed: bool


class LoadReport(CoreModel):
    profile: str
    run_id: str
    started_at: datetime
    duration_s: float
    requests: int
    rps: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    max_ms: float
    outcomes: dict[str, int]
    errors: dict[str, int]
    error_rate: float
    answered_rate: float
    billed_cost: Decimal | None
    list_cost: Decimal | None
    cost_per_answer: Decimal | None
    checks: tuple[Check, ...]

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)


SessionIssuer = Callable[[Principal], Awaitable[str]]
"""Opens a session for a principal where the API reads sessions; returns its id."""


def load_profile(path: Path) -> LoadProfile:
    return LoadProfile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def _percentile(values: Sequence[float], share: float) -> float:
    if not values:
        return 0.0
    if len(values) == 1:
        return values[0]
    return statistics.quantiles(values, n=100, method="inclusive")[round(share * 100) - 1]


async def _ask(
    client: httpx.AsyncClient, url: str, token: str, question: str
) -> tuple[float, str | None, str | None]:
    """(milliseconds, outcome, error) for one question."""
    started = time.monotonic()
    outcome: str | None = None
    try:
        async with client.stream(
            "POST", url, json={"question": question}, headers={SESSION_HEADER: token}
        ) as response:
            if response.status_code != 200:
                await response.aread()
                return (time.monotonic() - started) * 1000, None, f"http {response.status_code}"
            async for line in response.aiter_lines():
                if not line.startswith("data: "):
                    continue
                event = json.loads(line.removeprefix("data: "))
                if event.get("type") == "done":
                    outcome = str(event.get("outcome"))
                    break
    except httpx.HTTPError as exc:
        return (time.monotonic() - started) * 1000, None, type(exc).__name__
    elapsed = (time.monotonic() - started) * 1000
    if outcome is None:
        return elapsed, None, "stream ended without done"
    return elapsed, outcome, "failed outcome" if outcome == "failed" else None


async def run_load(
    profile: LoadProfile,
    settings: Settings,
    *,
    client: httpx.AsyncClient,
    issue: SessionIssuer,
    cost_settle_s: float = COST_SETTLE_S,
) -> LoadReport:
    """Run ``profile`` with ``client`` (its base URL is the API's) and measure it.
    ``issue`` opens a session for a principal in the API's session store."""
    run_id = uuid4().hex[:12]
    me = Principal(
        subject_id=f"load-{run_id}",
        kind=PrincipalKind.USER,
        display_name=f"Load test {profile.name}",
        roles=profile.principal.roles,
        db_role=profile.principal.db_role,
    )
    token = await issue(me)
    prefix = f"{settings.api.base_path}/{settings.api.version}"
    ask_url = f"{prefix}{settings.routes.ask}"

    latencies: list[float] = []
    outcomes: Counter[str] = Counter()
    errors: Counter[str] = Counter()

    async def user(index: int) -> None:
        for turn in range(profile.requests_per_user):
            question = profile.questions[(index + turn) % len(profile.questions)]
            elapsed, outcome, error = await _ask(client, ask_url, token, question)
            latencies.append(elapsed)
            if outcome is not None:
                outcomes[outcome] += 1
            if error is not None:
                errors[error] += 1
            if profile.think_time_ms:
                await asyncio.sleep(profile.think_time_ms / 1000)

    started_at = datetime.now(UTC)
    started = time.monotonic()
    await asyncio.gather(*(user(i) for i in range(profile.users)))
    duration = time.monotonic() - started

    billed, listed = await _run_cost(client, settings, issue, me, prefix, cost_settle_s)
    requests = len(latencies)
    answered = outcomes.get("answered", 0)
    ordered = sorted(latencies)
    per_answer = (
        (billed / answered).quantize(Decimal("0.000001"))
        if billed is not None and answered
        else None
    )
    report = {
        "profile": profile.name,
        "run_id": run_id,
        "started_at": started_at,
        "duration_s": round(duration, 3),
        "requests": requests,
        "rps": round(requests / duration, 3) if duration else 0.0,
        "p50_ms": round(_percentile(ordered, 0.50), 1),
        "p95_ms": round(_percentile(ordered, 0.95), 1),
        "p99_ms": round(_percentile(ordered, 0.99), 1),
        "max_ms": round(ordered[-1], 1) if ordered else 0.0,
        "outcomes": dict(outcomes),
        "errors": dict(errors),
        "error_rate": round(sum(errors.values()) / requests, 4) if requests else 0.0,
        "answered_rate": round(answered / requests, 4) if requests else 0.0,
        "billed_cost": billed,
        "list_cost": listed,
        "cost_per_answer": per_answer,
    }
    return LoadReport(**report, checks=_checks(profile.thresholds, report))  # type: ignore[arg-type]


async def _run_cost(
    client: httpx.AsyncClient,
    settings: Settings,
    issue: SessionIssuer,
    me: Principal,
    prefix: str,
    settle_s: float,
) -> tuple[Decimal | None, Decimal | None]:
    """The run user's billed and list spend today, from the cost report (None if unread)."""
    await asyncio.sleep(settle_s)
    admin = me.model_copy(update={"subject_id": f"{me.subject_id}-admin", "roles": {Role.ADMIN}})
    try:
        response = await client.get(
            f"{prefix}{settings.routes.admin}{costs_path()}",
            headers={SESSION_HEADER: await issue(admin)},
        )
    except httpx.HTTPError as exc:
        log.warning("the cost report could not be read: %s", type(exc).__name__)
        return None, None
    if response.status_code != 200:
        log.warning("the cost report could not be read: http %s", response.status_code)
        return None, None
    mine = [r for r in response.json()["rows"] if r["user"] == me.subject_id]
    billed = sum((Decimal(str(r["billed_cost"])) for r in mine), Decimal(0))
    listed = sum((Decimal(str(r["list_cost"])) for r in mine), Decimal(0))
    return billed, listed


def _checks(limits: Thresholds, report: dict[str, Any]) -> tuple[Check, ...]:
    checks = [
        Check(
            name="p50 latency",
            limit=f"<= {limits.p50_ms} ms",
            actual=f"{report['p50_ms']} ms",
            passed=report["p50_ms"] <= limits.p50_ms,
        ),
        Check(
            name="p95 latency",
            limit=f"<= {limits.p95_ms} ms",
            actual=f"{report['p95_ms']} ms",
            passed=report["p95_ms"] <= limits.p95_ms,
        ),
        Check(
            name="error rate",
            limit=f"<= {limits.max_error_rate:.2%}",
            actual=f"{report['error_rate']:.2%}",
            passed=report["error_rate"] <= limits.max_error_rate,
        ),
        Check(
            name="answered rate",
            limit=f">= {limits.min_answered_rate:.2%}",
            actual=f"{report['answered_rate']:.2%}",
            passed=report["answered_rate"] >= limits.min_answered_rate,
        ),
        Check(
            name="throughput",
            limit=f">= {limits.min_rps} req/s",
            actual=f"{report['rps']} req/s",
            passed=report["rps"] >= limits.min_rps,
        ),
    ]
    if limits.max_cost_per_answer > 0:
        per = report["cost_per_answer"]
        checks.append(
            Check(
                name="cost per answer",
                limit=f"<= {limits.max_cost_per_answer}",
                actual="unknown" if per is None else str(per),
                passed=per is not None and per <= limits.max_cost_per_answer,
            )
        )
    return tuple(checks)


def _print(report: LoadReport, written: Path) -> None:
    print(f"Load profile {report.profile!r}, run {report.run_id}")
    print(
        f"  {report.requests} requests in {report.duration_s}s ({report.rps} req/s); "
        f"p50 {report.p50_ms} ms, p95 {report.p95_ms} ms, p99 {report.p99_ms} ms"
    )
    print(f"  outcomes {report.outcomes}; errors {report.errors}")
    print(
        f"  billed {report.billed_cost}, list {report.list_cost}, "
        f"per answer {report.cost_per_answer}"
    )
    for check in report.checks:
        mark = "PASS" if check.passed else "FAIL"
        print(f"  {mark} {check.name}: {check.actual} (limit {check.limit})")
    print(f"  report: {written}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--profile", type=Path, default=DEFAULT_PROFILE)
    parser.add_argument("--base-url", help="the API's address; default API_HOST:API_PORT")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    settings = load_settings()
    profile = load_profile(args.profile)
    base_url = args.base_url or f"http://{settings.api.host}:{settings.api.port}"

    async def go() -> LoadReport:
        limits = httpx.Limits(max_connections=profile.users * 2)
        async with httpx.AsyncClient(
            base_url=base_url, timeout=profile.timeout_s, limits=limits
        ) as client:
            container = build_container(settings)
            await container.stores.open()  # the API's session store (META_DB), shared
            try:
                return await run_load(profile, settings, client=client, issue=container.auth.issue)
            finally:
                await container.close_stores()

    report = asyncio.run(go())
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    written = REPORT_DIR / f"{report.started_at:%Y%m%dT%H%M%S}-{report.profile}.json"
    written.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    _print(report, written)
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
