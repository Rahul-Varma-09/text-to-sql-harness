"""The cost ledger (P10.5): every LLM call's cost, kept, summed and watched against budgets.

``UsageCostRecorder`` forwards each costed call here (``consume``, synchronous and cheap: the
writes run as a background task; ``flush`` waits for them). For each call the ledger:

1. **Keeps it**: one ``cost.recorded`` event on the day's stream (``costs:<YYYY-MM-DD>``, UTC)
   in the event store, durable and shared, with who and what it was spent for
   (``UsageScope``: the user, the lane; background work no person asked for is the
   ``system`` user on the ``background`` lane), the purpose, model, source, tokens and cost.
2. **Sums billed spend** in the cache store (atomic ``incr`` in millionths, so every process
   adds to the same totals): the day's total and each user's.
3. **Alerts**: when a total reaches a share of its budget (``COST_ALERT_THRESHOLDS`` of
   ``COST_DAILY_BUDGET`` or ``COST_USER_DAILY_BUDGET``), one ``observability.cost.alert``
   audit entry and a warning log, once a day per budget and share (the first ``incr`` of
   the mark wins, across processes). A budget of 0 is none. Alerts never stop a call.

``report(start, end)`` folds the days' streams into the cost dashboard's data (P10.8): rows
by day, lane, model and user, totals, and each budget's state today. Replayed and fake calls
are kept and counted (tokens, list cost) but bill nothing.
"""

import asyncio
import logging
from collections import defaultdict
from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Final
from uuid import uuid4

from harness.core import (
    AuditEntry,
    AuditLog,
    CacheStore,
    Clock,
    CoreModel,
    EventDraft,
    EventStore,
    UsageScope,
    usage_scope,
)
from harness.observability.recorder import CostedUsage

log = logging.getLogger(__name__)

EVENT: Final = "cost.recorded"
ACTOR: Final = "system:cost-ledger"
SYSTEM_USER: Final = "system"
BACKGROUND_LANE: Final = "background"
MICROS: Final = Decimal(1_000_000)
ALERT_ACTION: Final = "observability.cost.alert"


def stream_id(day: date) -> str:
    return f"costs:{day.isoformat()}"


class CostRow(CoreModel):
    day: date
    lane: str
    model: str
    user: str
    calls: int
    input_tokens: int
    output_tokens: int
    billed_cost: Decimal
    list_cost: Decimal
    """What the calls cost at list price, whatever their source."""
    unpriced_calls: int


class BudgetState(CoreModel):
    scope: str
    """``all``, or ``user:<id>``."""
    budget: Decimal
    spent: Decimal
    share: float
    alerted: tuple[float, ...]
    """The thresholds already reached today."""


class CostReport(CoreModel):
    start: date
    end: date
    currency: str
    rows: tuple[CostRow, ...]
    billed_cost: Decimal
    list_cost: Decimal
    calls: int
    budgets: tuple[BudgetState, ...]
    """Today's budgets: the day's, and each user's who spent today (most spent first)."""


class CostLedger:
    def __init__(
        self,
        events: EventStore,
        cache: CacheStore,
        audit: AuditLog,
        clock: Clock,
        *,
        currency: str,
        daily_budget: Decimal,
        user_daily_budget: Decimal,
        thresholds: Sequence[float],
        retention_days: int,
        key_prefix: str,
    ) -> None:
        self._events, self._cache, self._audit, self._clock = events, cache, audit, clock
        self._currency = currency
        self._daily, self._user_daily = daily_budget, user_daily_budget
        self._thresholds = tuple(sorted(set(thresholds)))
        self._ttl = retention_days * 86_400
        self._prefix = f"{key_prefix}cost:"
        self._pending: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------------ writing

    def consume(self, costed: CostedUsage) -> None:
        """The recorder's forward: schedule the writes for this call in the running loop."""
        scope = usage_scope()
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:  # no loop (a sync caller): nothing to write with
            log.warning("LLM cost not kept: no running event loop")
            return
        task = loop.create_task(self._write(costed, scope))
        self._pending.add(task)
        task.add_done_callback(self._pending.discard)

    async def flush(self) -> None:
        """Wait for every write scheduled so far (tests, shutdown)."""
        while self._pending:
            await asyncio.gather(*list(self._pending), return_exceptions=True)

    async def _write(self, costed: CostedUsage, scope: UsageScope) -> None:
        usage = costed.usage
        day = usage.recorded_at.date()
        user = scope.user or SYSTEM_USER
        lane = scope.lane or BACKGROUND_LANE
        try:
            await self._events.append(
                stream_id(day),
                [
                    EventDraft(
                        type=EVENT,
                        actor_id=user,
                        occurred_at=usage.recorded_at,
                        payload={
                            "lane": lane,
                            "user": user,
                            "purpose": usage.purpose,
                            "tier": usage.tier.value,
                            "model": usage.model,
                            "source": usage.source,
                            "input_tokens": usage.input_tokens,
                            "output_tokens": usage.output_tokens,
                            "cache_read_tokens": usage.cache_read_tokens,
                            "cache_write_tokens": usage.cache_write_tokens,
                            "latency_ms": usage.latency_ms,
                            "cost": None if costed.cost is None else str(costed.cost),
                            "billable": costed.billable,
                        },
                    )
                ],
            )
            if costed.billable and costed.cost:
                micros = int(costed.cost * MICROS)
                total = await self._cache.incr(self._key(day, "all"), micros, self._ttl)
                await self._watch(day, "all", total, self._daily)
                mine = await self._cache.incr(self._key(day, f"user:{user}"), micros, self._ttl)
                await self._watch(day, f"user:{user}", mine, self._user_daily)
        except Exception:  # a cost that can't be kept never fails the call it came from
            log.exception("keeping an LLM call's cost failed")

    def _key(self, day: date, scope: str) -> str:
        return f"{self._prefix}{day.isoformat()}:{scope}"

    async def _watch(self, day: date, scope: str, spent_micros: int, budget: Decimal) -> None:
        if budget <= 0:
            return
        spent = Decimal(spent_micros) / MICROS
        for threshold in self._thresholds:
            if spent < budget * Decimal(str(threshold)):
                break
            mark = f"{self._key(day, scope)}:alert:{threshold}"
            if await self._cache.incr(mark, 1, self._ttl) != 1:
                continue  # already raised today, here or in another process
            share = float(spent / budget)
            log.warning(
                "LLM spend for %s reached %.0f%% of its daily budget (%s of %s %s)",
                scope,
                threshold * 100,
                spent.quantize(Decimal("0.01")),
                budget,
                self._currency,
            )
            await self._audit.record(
                AuditEntry(
                    entry_id=f"cost-alert-{uuid4().hex}",
                    at=self._clock.now(),
                    actor=ACTOR,
                    action=ALERT_ACTION,
                    subject=scope,
                    details={
                        "day": day.isoformat(),
                        "threshold": threshold,
                        "budget": str(budget),
                        "spent": str(spent),
                        "share": round(share, 4),
                        "currency": self._currency,
                    },
                    note=f"daily LLM spend reached {threshold:.0%} of the budget",
                )
            )

    # ------------------------------------------------------------------ reading

    async def spent(self, day: date, scope: str = "all") -> Decimal:
        raw = await self._cache.get(self._key(day, scope))
        return Decimal(int(raw)) / MICROS if raw else Decimal(0)

    async def report(self, start: date, end: date) -> CostReport:
        """The cost dashboard's data for ``start``..``end`` (inclusive, UTC days)."""
        if end < start:
            raise ValueError("the end comes before the start")
        rows: dict[tuple[date, str, str, str], dict[str, int | Decimal]] = defaultdict(
            lambda: {
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "billed_cost": Decimal(0),
                "list_cost": Decimal(0),
                "unpriced_calls": 0,
            }
        )
        today_users: dict[str, Decimal] = defaultdict(Decimal)
        today = self._clock.now().date()
        day = start
        while day <= end:
            for event in await self._events.read(stream_id(day)):
                p = event.payload
                key = (day, str(p["lane"]), str(p["model"]), str(p["user"]))
                row = rows[key]
                row["calls"] += 1
                row["input_tokens"] += int(str(p["input_tokens"]))
                row["output_tokens"] += int(str(p["output_tokens"]))
                if p["cost"] is None:
                    row["unpriced_calls"] += 1
                    continue
                cost = Decimal(str(p["cost"]))
                row["list_cost"] += cost
                if p["billable"]:
                    row["billed_cost"] += cost
                    if day == today:
                        today_users[str(p["user"])] += cost
            day += timedelta(days=1)
        out = tuple(
            CostRow(day=d, lane=lane, model=model, user=user, **values)  # type: ignore[arg-type]
            for (d, lane, model, user), values in sorted(rows.items())
        )
        budgets = [await self._budget(today, "all", self._daily)]
        for user in sorted(today_users, key=lambda u: -today_users[u]):
            budgets.append(await self._budget(today, f"user:{user}", self._user_daily))
        return CostReport(
            start=start,
            end=end,
            currency=self._currency,
            rows=out,
            billed_cost=sum((r.billed_cost for r in out), Decimal(0)),
            list_cost=sum((r.list_cost for r in out), Decimal(0)),
            calls=sum(r.calls for r in out),
            budgets=tuple(budgets),
        )

    async def _budget(self, day: date, scope: str, budget: Decimal) -> BudgetState:
        spent = await self.spent(day, scope)
        alerted: list[float] = []
        for t in self._thresholds:
            if await self._cache.get(f"{self._key(day, scope)}:alert:{t}") is not None:
                alerted.append(t)
        share = float(spent / budget) if budget > 0 else 0.0
        return BudgetState(
            scope=scope, budget=budget, spent=spent, share=share, alerted=tuple(alerted)
        )
