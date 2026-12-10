"""P2.6 drafting through the real LLM factory on replayed responses (``LLM_MODE=replay`` from
.env.test; ``make record`` re-records against the live small model). Asserts what any good
set of drafts satisfies: every candidate answered, names that are identifiers and taken by
nothing else, the filter described, money formatted as currency, nothing certified."""

import asyncio
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.llm import build_llm
from harness.config import Settings
from harness.core import FakeClock, InMemoryUsageSink, QueryLogEntry
from harness.observability import Tracer
from harness.semantic import DRAFTING_SKILL, Candidate, MetricDrafter, mine
from harness.skills import load_skill, parse_pins
from testkit.semantic import load_starter

REPO = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
MODEL = asyncio.run(load_starter())
LOG = [
    # people keep computing these by hand on the seed's tables
    "SELECT sum(total_amount) AS delivered_rev FROM silver.order_summary "
    "WHERE order_status = 'delivered' AND order_date >= '2026-11-01'",
    "SELECT uniqExact(customer_id) AS buyers FROM silver.order_summary",
    "SELECT sum(tax_amount) FROM silver.order_summary",
    "SELECT avg(delivery_charges) AS avg_delivery_fee FROM silver.sz_shipment "
    "WHERE channel = 'app'",
    "SELECT max(order_id) FROM silver.order_summary",
]
NAME = re.compile(r"^[a-z][a-z0-9_]{0,39}$")


def candidates() -> list[Candidate]:
    entries = [
        QueryLogEntry(statement=s, executed_at=NOW - timedelta(minutes=i), duration_ms=5)
        for i, s in enumerate(LOG)
    ]
    return list(mine(entries, MODEL, "dw_ch", "clickhouse", min_statements=1).candidates)


async def test_replayed_drafts(llm_settings: Settings) -> None:
    usage = InMemoryUsageSink()
    llm = build_llm(llm_settings, usage_sink=usage, clock=FakeClock(NOW), tracer=Tracer("llm"))
    skill = load_skill(
        REPO / llm_settings.skills.dir, DRAFTING_SKILL, parse_pins(llm_settings.skills.pinned)
    )
    s = llm_settings.semantic
    drafter = MetricDrafter(llm, skill, batch=s.draft_batch, max_tokens=s.draft_max_tokens)
    found = candidates()
    results = await drafter.draft(found, MODEL)
    assert len(usage.records) == 1  # one batch
    assert len(results) == len(found) == 5
    assert all(r.reason != "failed" and r.reason != "missing" for r in results)
    kept = {r.candidate.definition.text(): r.metric for r in results if r.metric is not None}
    for metric in kept.values():
        assert metric is not None
        assert NAME.match(metric.name), metric.name
        assert not metric.certified
        assert metric.description.strip()
    delivered = kept["sum(total_amount) where order_status equals delivered"]
    assert delivered is not None
    assert "deliver" in delivered.description.lower()
    assert delivered.format == "currency"
    buyers = kept["count(distinct customer_id)"]
    assert buyers is not None
    assert buyers.format == "number"
    # the max of an id means nothing to the business: left out, or at least not money
    top_id = kept.get("max(order_id)")
    assert top_id is None or top_id.format != "currency"
    names = [m.name for m in kept.values()]
    assert len(names) == len(set(names))
    orders = MODEL.entity("orders")
    assert orders is not None
    assert not {m.name for m in orders.metrics} & set(names)
