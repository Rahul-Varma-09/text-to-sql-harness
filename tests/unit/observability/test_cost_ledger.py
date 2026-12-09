"""P10.5 the cost ledger: every LLM call kept with who and what it was spent for, spend summed
in the shared cache, budget alerts once a day per budget and share (across processes), the
dashboard report, attribution by the ask pipeline and the orchestrator, and the admin view."""

import asyncio
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from harness.config import Settings
from harness.core import (
    FakeClock,
    InMemoryAuditLog,
    InMemoryCacheStore,
    InMemoryEventStore,
    LlmRequest,
    LlmTier,
    Role,
    UsageRecord,
    UsageScope,
    reset_usage_scope,
    set_usage_scope,
    usage_scope,
)
from harness.observability import CostedUsage, CostLedger, Telemetry
from testkit.asklab import ASHA, Lab

NOW = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
TODAY = NOW.date()


def costed(
    cost: str | None = "0.10", *, source: str = "live", model: str = "small", at: datetime = NOW
) -> CostedUsage:
    usage = UsageRecord(
        purpose="answer_composition",
        tier=LlmTier.SMALL,
        model=model,
        source=source,  # type: ignore[arg-type]
        input_tokens=1_000,
        output_tokens=200,
        cache_read_tokens=0,
        cache_write_tokens=0,
        latency_ms=40,
        stop_reason="end_turn",
        recorded_at=at,
    )
    return CostedUsage(
        usage=usage,
        cost=None if cost is None else Decimal(cost),
        currency="USD",
        billable=source == "live",
    )


class Rig:
    def __init__(
        self,
        *,
        daily: str = "1.00",
        user_daily: str = "0.50",
        cache: InMemoryCacheStore | None = None,
        audit: InMemoryAuditLog | None = None,
        events: InMemoryEventStore | None = None,
    ) -> None:
        self.clock = FakeClock(NOW)
        self.cache = cache or InMemoryCacheStore()
        self.audit = audit or InMemoryAuditLog()
        self.events = events or InMemoryEventStore()
        self.ledger = CostLedger(
            self.events,
            self.cache,
            self.audit,
            self.clock,
            currency="USD",
            daily_budget=Decimal(daily),
            user_daily_budget=Decimal(user_daily),
            thresholds=(0.5, 0.8, 1.0),
            retention_days=35,
            key_prefix="t:",
        )

    async def spend(self, *calls: CostedUsage, user: str = "u-asha", lane: str = "L1") -> None:
        token = set_usage_scope(user=user, lane=lane)
        try:
            for call in calls:
                self.ledger.consume(call)
            await self.ledger.flush()
        finally:
            reset_usage_scope(token)

    async def alerts(self) -> list[tuple[str, float]]:
        entries = await self.audit.entries(action_prefix="observability.cost.alert")
        return sorted((e.subject, float(str(e.details["threshold"]))) for e in entries)


async def test_each_call_is_kept_with_who_and_what_it_was_for() -> None:
    rig = Rig()
    await rig.spend(costed("0.10"), costed("0.05", model="big"), lane="L2")
    await rig.spend(costed("0.02", source="replay"), user="u-ravi", lane="agent.analyst")
    events = await rig.events.read(f"costs:{TODAY.isoformat()}")
    assert [(e.payload["user"], e.payload["lane"], e.payload["model"]) for e in events] == [
        ("u-asha", "L2", "small"),
        ("u-asha", "L2", "big"),
        ("u-ravi", "agent.analyst", "small"),
    ]
    report = await rig.ledger.report(TODAY, TODAY)
    assert [(r.lane, r.model, r.user, r.billed_cost, r.list_cost) for r in report.rows] == [
        ("L2", "big", "u-asha", Decimal("0.05"), Decimal("0.05")),
        ("L2", "small", "u-asha", Decimal("0.10"), Decimal("0.10")),
        ("agent.analyst", "small", "u-ravi", Decimal(0), Decimal("0.02")),  # replay bills 0
    ]
    assert (report.billed_cost, report.list_cost, report.calls) == (
        Decimal("0.15"),
        Decimal("0.17"),
        3,
    )
    assert await rig.ledger.spent(TODAY) == Decimal("0.15")


async def test_background_work_is_the_system_on_the_background_lane() -> None:
    rig = Rig()
    assert usage_scope() == UsageScope()
    rig.ledger.consume(costed())
    await rig.ledger.flush()
    (event,) = await rig.events.read(f"costs:{TODAY.isoformat()}")
    assert (event.payload["user"], event.payload["lane"]) == ("system", "background")


async def test_unpriced_calls_are_counted_not_costed() -> None:
    rig = Rig()
    await rig.spend(costed(None))
    (row,) = (await rig.ledger.report(TODAY, TODAY)).rows
    assert (row.calls, row.unpriced_calls, row.billed_cost) == (1, 1, Decimal(0))


async def test_alerts_fire_once_per_share_of_each_budget(caplog: pytest.LogCaptureFixture) -> None:
    rig = Rig(daily="1.00", user_daily="0.50")
    await rig.spend(costed("0.30"))  # day 30%, user 60%
    assert await rig.alerts() == [("user:u-asha", 0.5)]
    await rig.spend(costed("0.30"))  # day 60%, user 120%
    assert await rig.alerts() == [
        ("all", 0.5),
        ("user:u-asha", 0.5),
        ("user:u-asha", 0.8),
        ("user:u-asha", 1.0),
    ]
    await rig.spend(costed("0.01"))  # nothing new crossed
    assert len(await rig.alerts()) == 4
    assert "reached 100% of its daily budget" in caplog.text

    report = await rig.ledger.report(TODAY, TODAY)
    day, mine = report.budgets
    assert (day.scope, day.spent, day.alerted) == ("all", Decimal("0.61"), (0.5,))
    assert (mine.scope, mine.alerted) == ("user:u-asha", (0.5, 0.8, 1.0))
    assert mine.share > 1


async def test_two_processes_share_spend_and_alert_once() -> None:
    shared = Rig(daily="1.00", user_daily="0")
    other = Rig(cache=shared.cache, audit=shared.audit, events=shared.events, user_daily="0")
    await asyncio.gather(
        shared.spend(*(costed("0.10") for _ in range(6))),
        other.spend(*(costed("0.10") for _ in range(6))),
    )
    assert await shared.ledger.spent(TODAY) == Decimal("1.20")
    assert await shared.alerts() == [("all", 0.5), ("all", 0.8), ("all", 1.0)]


async def test_a_zero_budget_never_alerts() -> None:
    rig = Rig(daily="0", user_daily="0")
    await rig.spend(costed("5.00"))
    assert await rig.alerts() == []


async def test_a_new_day_starts_from_nothing() -> None:
    rig = Rig()
    await rig.spend(costed("0.90"))
    tomorrow = NOW + timedelta(days=1)
    rig.clock.advance(timedelta(days=1))
    await rig.spend(costed("0.10", at=tomorrow))
    assert await rig.ledger.spent(tomorrow.date()) == Decimal("0.10")
    report = await rig.ledger.report(TODAY, tomorrow.date())
    assert [r.day for r in report.rows] == [TODAY, tomorrow.date()]


def test_no_running_loop_keeps_nothing_and_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    Rig().ledger.consume(costed())
    assert "no running event loop" in caplog.text


async def test_a_failing_store_never_fails_the_call(caplog: pytest.LogCaptureFixture) -> None:
    rig = Rig()

    async def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("store down")

    rig.events.append = broken  # type: ignore[method-assign]
    await rig.spend(costed())
    assert "keeping an LLM call's cost failed" in caplog.text


def test_a_backwards_range_is_refused() -> None:
    with pytest.raises(ValueError, match="before"):
        asyncio.run(Rig().ledger.report(TODAY, TODAY - timedelta(days=1)))


# ------------------------------------------------------------------ attribution


@pytest.fixture
def lab(settings: Settings, telemetry: Telemetry) -> Lab:
    return Lab(settings, telemetry)


@pytest.fixture
def client(lab: Lab) -> Iterator[TestClient]:
    with TestClient(create_app(container=lab.container)) as client:
        yield client


def test_a_question_is_spent_for_its_user_on_its_lane(client: TestClient, lab: Lab) -> None:
    seen: dict[str, UsageScope] = {}
    responders = lab.llm._responses
    route, compose = responders["router"], responders["answer_composition"]

    def spy(purpose: str, inner: Any) -> Any:
        def respond(request: LlmRequest) -> str:
            seen[purpose] = usage_scope()
            return str(inner(request) if callable(inner) else inner)

        return respond

    responders["router"] = spy("router", route)
    responders["answer_composition"] = spy("answer_composition", compose)
    s = lab.container.settings
    url = f"{s.api.base_path}/{s.api.version}{s.routes.ask}"
    with client.stream(
        "POST", url, json={"question": "shipments by channel"}, headers=lab.headers()
    ) as r:
        assert r.status_code == 200
        list(r.iter_lines())
    assert seen["router"] == UsageScope(user=ASHA.subject_id, lane="routing")
    assert seen["answer_composition"] == UsageScope(user=ASHA.subject_id, lane="L1")
    assert usage_scope() == UsageScope()  # nothing left behind


async def test_a_task_is_spent_for_its_user_on_its_kind() -> None:
    from harness.core import TaskResult
    from testkit.governed import SETTLE, task
    from testkit.governed import Rig as Orchestration

    rig = Orchestration()
    seen: list[UsageScope] = []

    async def spy(envelope: Any, ctx: Any) -> TaskResult:
        seen.append(usage_scope())
        return TaskResult()

    rig.inner.register("test.spy", spy)
    job = task("test.spy")
    await rig.orch.submit(job, await rig.user_token())
    await rig.orch.wait(job.task_id, SETTLE)
    assert seen == [UsageScope(user=ASHA.subject_id, lane="test.spy")]
    assert usage_scope() == UsageScope()  # the task's own asyncio task kept it


# ------------------------------------------------------------------ the admin view


def test_admins_read_the_cost_report(client: TestClient, lab: Lab) -> None:
    s = lab.container.settings
    url = f"{s.api.base_path}/{s.api.version}{s.routes.admin}/costs"
    admin = ASHA.model_copy(update={"roles": frozenset({Role.ADMIN})})
    report = client.get(url, headers=lab.headers(admin))
    assert report.status_code == 200
    body = report.json()
    assert (body["currency"], body["budgets"][0]["scope"]) == ("USD", "all")
    assert date.fromisoformat(body["end"]) - date.fromisoformat(body["start"]) == timedelta(6)
    assert client.get(url, headers=lab.headers()).status_code == 403
    backwards = client.get(
        url, params={"from": "2026-12-09", "to": "2026-12-01"}, headers=lab.headers(admin)
    )
    assert backwards.status_code == 422
    too_long = client.get(
        url, params={"from": "2026-01-01", "to": "2026-12-01"}, headers=lab.headers(admin)
    )
    assert too_long.status_code == 422


async def test_closing_the_stores_waits_for_costs_in_flight(
    settings: Settings, telemetry: Telemetry
) -> None:
    """A run's last call is costed in the background: closing the stores first lost its write
    ("pool is already closed" after an eval run)."""
    container = Lab(settings, telemetry).container
    closed_with: list[int] = []
    container.costs.consume(costed(at=datetime.now(UTC)))
    pending = len(container.costs._pending)
    original = container.stores.close

    async def recording_close() -> None:
        closed_with.append(len(container.costs._pending))
        await original()

    container.stores.close = recording_close  # type: ignore[method-assign]
    await container.close_stores()
    assert pending == 1
    assert closed_with == [0]
