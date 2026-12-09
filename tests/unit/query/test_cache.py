"""P3.10 caches: hit, miss and staleness for the result cache (by statement and role) and the
semantic cache (by resolved plan, model version, scope and answer style), on the in-memory
store with a clock the tests move."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from harness.core import (
    CompiledQuery,
    FakeClock,
    InMemoryCacheStore,
    Principal,
    PrincipalKind,
    QueryIR,
    QueryPlan,
    Role,
)
from harness.observability import Tracer
from harness.query import (
    Answer,
    Planner,
    ResultCache,
    SemanticCache,
    semantic_version,
)
from testkit.composition import BY_CITY, BY_CITY_ROWS, execution
from testkit.semantic import load_starter

REPO = Path(__file__).resolve().parents[3]
MODEL = asyncio.run(
    load_starter()
)  # nothing certified: certifying a metric must change the version
VERSION = semantic_version(MODEL)
NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
TTL = 3600
SQL = CompiledQuery(
    engine="clickhouse", statement="SELECT city, sum(total_amount) FROM t LIMIT 101"
)


def _user(db_role: str = "harness_ro", domains: frozenset[str] = frozenset()) -> Principal:
    roles = {Role.VIEWER, *({Role.DOMAIN_HEAD} if domains else set())}
    return Principal(
        subject_id="u-asha",
        kind=PrincipalKind.USER,
        display_name="Asha",
        roles=frozenset(roles),
        domains=domains,
        db_role=db_role,
    )


def _plan(ir: dict[str, Any] = BY_CITY, today: datetime = NOW) -> QueryPlan:
    planner = Planner(
        {"dw_ch": "clickhouse"}, FakeClock(today), max_rows=100, timezone="Asia/Kolkata"
    )
    return planner.plan(QueryIR.model_validate(ir), MODEL)


def _caches(
    clock: FakeClock, style: str = "skill-v1:indian:₹"
) -> tuple[ResultCache, SemanticCache, InMemoryCacheStore]:
    store = InMemoryCacheStore(clock)
    return (
        ResultCache(store, clock, ttl_s=TTL),
        SemanticCache(store, clock, ttl_s=TTL, answer_style=style),
        store,
    )


def _answer(fallback: bool = False) -> tuple[Any, Answer]:
    _, done = execution(BY_CITY, BY_CITY_ROWS, MODEL)
    return done, Answer(
        headline="Pune led.",
        sections=(),
        chart=done.chart,
        fallback=fallback,
        skill="answer-composition@1.0.0",
    )


# ------------------------------------------------------------------ result cache


async def test_result_miss_then_hit_with_its_age() -> None:
    clock = FakeClock(NOW)
    results, _, _ = _caches(clock)
    plan, done = execution(BY_CITY, BY_CITY_ROWS, MODEL)
    assert await results.get(plan, SQL, _user()) is None
    await results.put(plan, SQL, _user(), done.result)
    clock.advance(timedelta(minutes=10))
    hit = await results.get(plan, SQL, _user())
    assert hit is not None
    assert (hit.result, hit.fetched_at, hit.age_s) == (done.result, NOW, 600)


async def test_results_are_kept_apart_by_role_and_statement() -> None:
    clock = FakeClock(NOW)
    results, _, _ = _caches(clock)
    plan, done = execution(BY_CITY, BY_CITY_ROWS, MODEL)
    await results.put(plan, SQL, _user("harness_ro"), done.result)
    assert await results.get(plan, SQL, _user("harness_pune")) is None  # row policies differ
    other = SQL.model_copy(update={"statement": SQL.statement.replace("101", "5")})
    assert await results.get(plan, other, _user()) is None


async def test_results_go_stale() -> None:
    clock = FakeClock(NOW)
    results, _, _ = _caches(clock)
    plan, done = execution(BY_CITY, BY_CITY_ROWS, MODEL)
    await results.put(plan, SQL, _user(), done.result)
    clock.advance(timedelta(minutes=30))
    assert await results.get(plan, SQL, _user(), max_age_s=900) is None  # fresher asked for
    assert await results.get(plan, SQL, _user(), max_age_s=0) is None  # "fresh data, please"
    assert await results.get(plan, SQL, _user(), max_age_s=7200) is not None  # capped at the TTL
    clock.advance(timedelta(seconds=TTL - 30 * 60 - 1))
    assert await results.get(plan, SQL, _user()) is not None  # one second left
    clock.advance(timedelta(seconds=1))
    assert await results.get(plan, SQL, _user()) is None  # expired at exactly the TTL


async def test_a_sources_results_can_be_dropped() -> None:
    clock = FakeClock(NOW)
    results, _, _ = _caches(clock)
    plan, done = execution(BY_CITY, BY_CITY_ROWS, MODEL)
    await results.put(plan, SQL, _user(), done.result)
    assert await results.invalidate_source("other_source") == 0
    assert await results.invalidate_source("dw_ch") == 1
    assert await results.get(plan, SQL, _user()) is None


async def test_an_unreadable_entry_is_a_miss_and_is_removed() -> None:
    clock = FakeClock(NOW)
    results, _, store = _caches(clock)
    plan, _ = execution(BY_CITY, BY_CITY_ROWS, MODEL)
    key = ResultCache.key(plan, SQL, _user())
    await store.set(key, b'{"written by": "an older harness"}', TTL)
    assert await results.get(plan, SQL, _user()) is None
    assert await store.get(key) is None


# ------------------------------------------------------------------ semantic cache


async def test_the_same_resolved_question_hits_on_another_day() -> None:
    clock = FakeClock(NOW)
    _, answers, _ = _caches(clock)
    done, answer = _answer()
    asked_dec_2 = _plan(today=NOW)
    asked_dec_15 = _plan(today=NOW + timedelta(days=13))  # "previous 3 months": still Sep-Nov
    assert asked_dec_2.window == asked_dec_15.window
    assert await answers.put(
        asked_dec_2, VERSION, _user(), execution=done, answer=answer, statement="S"
    )
    hit = await answers.get(asked_dec_15, VERSION, _user())
    assert hit is not None
    assert (hit.answer, hit.execution, hit.statement) == (answer, done, "S")


async def test_a_different_window_misses() -> None:
    clock = FakeClock(NOW)
    _, answers, _ = _caches(clock)
    done, answer = _answer()
    await answers.put(
        _plan(today=NOW), VERSION, _user(), execution=done, answer=answer, statement="S"
    )
    next_month = _plan(today=datetime(2027, 1, 5, tzinfo=UTC))  # Oct-Dec now
    assert await answers.get(next_month, VERSION, _user()) is None


async def test_a_change_to_the_semantic_model_misses() -> None:
    clock = FakeClock(NOW)
    _, answers, _ = _caches(clock)
    done, answer = _answer()
    await answers.put(_plan(), VERSION, _user(), execution=done, answer=answer, statement="S")
    orders = MODEL.entity("orders")
    assert orders is not None
    certified = orders.model_copy(
        update={"metrics": tuple(m.model_copy(update={"certified": True}) for m in orders.metrics)}
    )
    changed = MODEL.model_copy(
        update={"entities": tuple(certified if e.name == "orders" else e for e in MODEL.entities)}
    )
    assert semantic_version(changed) != VERSION
    assert await answers.get(_plan(), semantic_version(changed), _user()) is None


@pytest.mark.parametrize(
    "other",
    [_user(db_role="harness_pune"), _user(domains=frozenset({"sales"}))],
    ids=["another role", "other domains"],
)
async def test_another_scope_misses(other: Principal) -> None:
    clock = FakeClock(NOW)
    _, answers, _ = _caches(clock)
    done, answer = _answer()
    await answers.put(_plan(), VERSION, _user(), execution=done, answer=answer, statement="S")
    assert await answers.get(_plan(), VERSION, other) is None


async def test_answers_written_another_way_miss() -> None:
    clock = FakeClock(NOW)
    store = InMemoryCacheStore(clock)
    done, answer = _answer()
    old = SemanticCache(store, clock, ttl_s=TTL, answer_style="skill-v1:indian:₹")
    await old.put(_plan(), VERSION, _user(), execution=done, answer=answer, statement="S")
    new = SemanticCache(store, clock, ttl_s=TTL, answer_style="skill-v2:indian:₹")
    assert await new.get(_plan(), VERSION, _user()) is None


async def test_fallback_answers_are_not_stored() -> None:
    clock = FakeClock(NOW)
    _, answers, _ = _caches(clock)
    done, answer = _answer(fallback=True)
    assert not await answers.put(
        _plan(), VERSION, _user(), execution=done, answer=answer, statement="S"
    )
    assert await answers.get(_plan(), VERSION, _user()) is None


async def test_answers_go_stale_and_can_be_cleared() -> None:
    clock = FakeClock(NOW)
    _, answers, _ = _caches(clock)
    done, answer = _answer()
    rows_read = NOW - timedelta(minutes=20)  # served from the result cache when composed
    await answers.put(
        _plan(),
        VERSION,
        _user(),
        execution=done,
        answer=answer,
        statement="S",
        fetched_at=rows_read,
    )
    hit = await answers.get(_plan(), VERSION, _user())
    assert hit is not None
    assert hit.age_s == 20 * 60  # the age of the data, not of the answer
    assert await answers.get(_plan(), VERSION, _user(), max_age_s=600) is None
    assert await answers.invalidate() == 1
    assert await answers.get(_plan(), VERSION, _user()) is None


async def test_spans_say_hit_or_miss_and_why() -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    clock = FakeClock(NOW)
    store = InMemoryCacheStore(clock)
    results = ResultCache(store, clock, ttl_s=TTL, tracer=Tracer("query", provider))
    plan, done = execution(BY_CITY, BY_CITY_ROWS, MODEL)
    await results.get(plan, SQL, _user())
    await results.put(plan, SQL, _user(), done.result)
    clock.advance(timedelta(seconds=90))
    await results.get(plan, SQL, _user())
    await results.get(plan, SQL, _user(), max_age_s=60)
    spans = [(s.name, dict(s.attributes or {})) for s in exporter.get_finished_spans()]
    assert spans == [
        (
            "query.result_cache",
            {
                "t2s.stage": "result_cache",
                "t2s.module": "query",
                "t2s.cache.hit": False,
                "t2s.cache.miss": "not cached",
            },
        ),
        (
            "query.result_cache",
            {
                "t2s.stage": "result_cache",
                "t2s.module": "query",
                "t2s.cache.hit": True,
                "t2s.cache.age_s": 90.0,
            },
        ),
        (
            "query.result_cache",
            {
                "t2s.stage": "result_cache",
                "t2s.module": "query",
                "t2s.cache.hit": False,
                "t2s.cache.miss": "older than asked for",
            },
        ),
    ]
