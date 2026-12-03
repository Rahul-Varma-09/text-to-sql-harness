"""Behaviour specific to the fakes, beyond what the port contracts require."""

from datetime import UTC, datetime, timedelta

import pytest

from harness.core import (
    CompiledQuery,
    FakeClock,
    FakeLlmClient,
    FakeTable,
    InMemorySourceAdapter,
    InMemoryVectorStore,
    LlmMessage,
    LlmRequest,
    LlmTier,
    ObjectRef,
    Principal,
    PrincipalKind,
    QueryFailedError,
    QueryLimitExceededError,
    Role,
    SourceUnavailableError,
    VectorDocument,
)

START = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)
PRINCIPAL = Principal(
    subject_id="u-1",
    kind=PrincipalKind.USER,
    display_name="Asha",
    roles=frozenset({Role.VIEWER}),
    db_role="sales_reader",
)
TABLE = FakeTable(
    name="t",
    columns=(("city", "TEXT"), ("n", "INTEGER")),
    rows=(("Pune", 1), ("Pune", 2), (None, 3), ("Mumbai", None)),
)


def _request(
    purpose: str = "router", max_tokens: int = 50, stop: tuple[str, ...] = ()
) -> LlmRequest:
    return LlmRequest(
        tier=LlmTier.SMALL,
        purpose=purpose,
        system="sys prompt",
        messages=(LlmMessage(role="user", content="revenue by city"),),
        max_tokens=max_tokens,
        stop=stop,
    )


def _source(**kwargs: object) -> InMemorySourceAdapter:
    return InMemorySourceAdapter("src", [TABLE], clock=FakeClock(START), **kwargs)  # type: ignore[arg-type]


# ------------------------------------------------------------------ clock


def test_fake_clock_advances_and_ticks() -> None:
    clock = FakeClock(START, tick=timedelta(seconds=2))
    assert clock.now() == START
    assert clock.now() == START + timedelta(seconds=2)
    clock.advance(timedelta(minutes=1))
    assert clock.now() == START + timedelta(minutes=1, seconds=4)


@pytest.mark.parametrize(
    ("start", "tick"),
    [(datetime(2026, 1, 1), timedelta(0)), (START, timedelta(seconds=-1))],
)
def test_fake_clock_rejects_bad_setup(start: datetime, tick: timedelta) -> None:
    with pytest.raises(ValueError, match=r"timezone|negative"):
        FakeClock(start, tick)


def test_fake_clock_never_goes_back() -> None:
    with pytest.raises(ValueError, match="forward"):
        FakeClock(START).advance(timedelta(seconds=-1))


# ------------------------------------------------------------------ llm


async def test_fake_llm_records_calls_and_counts_tokens() -> None:
    client = FakeLlmClient({"router": "lane L1", "ir_generation": lambda r: r.purpose.upper()})
    response = await client.complete(_request())
    assert response.text == "lane L1"
    assert response.usage.input_tokens == 5  # "sys prompt revenue by city"
    assert response.usage.output_tokens == 2
    assert (await client.complete(_request("ir_generation"))).text == "IR_GENERATION"
    assert [c.purpose for c in client.calls] == ["router", "ir_generation"]


async def test_fake_llm_refuses_unscripted_purpose() -> None:
    with pytest.raises(LookupError, match="composer"):
        await FakeLlmClient({}).complete(_request("composer"))


async def test_fake_llm_applies_stop_and_max_tokens() -> None:
    client = FakeLlmClient({"router": "one two three END four"})
    stopped = await client.complete(_request(stop=("END",)))
    assert (stopped.text, stopped.stop_reason) == ("one two three ", "stop_sequence")
    capped = await client.complete(_request(max_tokens=2))
    assert (capped.text, capped.stop_reason) == ("one two", "max_tokens")


# ------------------------------------------------------------------ vector


async def test_fake_vector_scores_are_deterministic_word_overlap() -> None:
    store = InMemoryVectorStore()
    await store.upsert("c", [VectorDocument(id="a", text="revenue by city")])
    (hit,) = await store.search("c", "revenue by city", top_k=1)
    assert hit.score == pytest.approx(1.0)
    with pytest.raises(ValueError, match="top_k"):
        await store.search("c", "x", top_k=0)


# ------------------------------------------------------------------ source


async def test_fake_source_profiles_values() -> None:
    city, n = await _source(top_values=1).profile(ObjectRef(namespace="main", name="t"), 3)
    assert city.sampled_rows == 3
    assert city.null_fraction == pytest.approx(1 / 3)
    assert city.top_values == (("Pune", 2),)
    assert (n.min_value, n.max_value, n.distinct_estimate) == (1, 3, 3)


async def test_fake_source_unknown_object() -> None:
    with pytest.raises(QueryFailedError, match="unknown object"):
        await _source().profile(ObjectRef(namespace="main", name="missing"), 10)


async def test_fake_source_runs_under_role_and_logs_queries() -> None:
    source = _source()
    query = CompiledQuery(
        engine="memory", statement="SELECT city FROM t WHERE n = :n", parameters={"n": 2}
    )
    result = await source.execute(query, PRINCIPAL, max_rows=10, timeout_s=5)
    assert result.rows == (("Pune",),)
    assert result.columns[0].native_type == "TEXT"
    assert source.executed_roles == ["sales_reader"]
    (entry,) = await source.read_query_log(since=START, limit=10)
    assert (entry.statement, entry.user, entry.executed_at) == (
        query.statement,
        "sales_reader",
        START,
    )


async def test_fake_source_translates_engine_errors() -> None:
    bad = CompiledQuery(engine="memory", statement="SELECT nope FROM t")
    with pytest.raises(QueryFailedError):
        await _source().execute(bad, PRINCIPAL, max_rows=10, timeout_s=5)


async def test_fake_source_enforces_timeout() -> None:
    slow = CompiledQuery(
        engine="memory",
        statement="WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c) "
        "SELECT COUNT(*) FROM c",
    )
    with pytest.raises(QueryLimitExceededError):
        await _source().execute(slow, PRINCIPAL, max_rows=1, timeout_s=0.01)


async def test_unavailable_source() -> None:
    source = _source(available=False)
    assert not (await source.test_connection()).ok
    with pytest.raises(SourceUnavailableError):
        await source.introspect()
