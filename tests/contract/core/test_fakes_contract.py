"""T2: every in-memory fake (and SystemClock) passes its port's contract suite."""

from datetime import UTC, datetime, timedelta

import pytest

from harness.core import (
    AuditLog,
    CacheStore,
    CatalogStore,
    Clock,
    CompiledQuery,
    EventStore,
    FakeClock,
    FakeLlmClient,
    FakeQueryCompiler,
    FakeTable,
    FindingStore,
    ForecastStore,
    InMemoryAuditLog,
    InMemoryCacheStore,
    InMemoryCatalogStore,
    InMemoryEventStore,
    InMemoryFindingStore,
    InMemoryForecastStore,
    InMemorySemanticStore,
    InMemorySkillStore,
    InMemorySourceAdapter,
    InMemoryUsageSink,
    InMemoryUserStore,
    InMemoryVectorStore,
    LlmClient,
    ObjectRef,
    QueryCompiler,
    QueryLogEntry,
    SemanticStore,
    SkillStore,
    SourceAdapter,
    SystemClock,
    UsageSink,
    UserStore,
    VectorStore,
)
from testkit.contracts import (
    AuditLogContract,
    CacheStoreContract,
    CatalogStoreContract,
    ClockContract,
    EventStoreContract,
    FindingStoreContract,
    ForecastStoreContract,
    LlmClientContract,
    QueryCompilerContract,
    SemanticStoreContract,
    SkillStoreContract,
    SourceAdapterContract,
    UsageSinkContract,
    UserStoreContract,
    VectorStoreContract,
)
from testkit.contracts.cache import Age

START = datetime(2026, 11, 30, 9, 0, tzinfo=UTC)

ORDERS = FakeTable(
    name="sz_shipment",
    columns=(("id", "INTEGER"), ("city", "TEXT"), ("amount", "REAL"), ("coupon", "TEXT")),
    rows=(
        (1, "Pune", 1200.0, None),
        (2, "Mumbai", 800.5, "DIWALI"),
        (3, "Pune", 450.0, None),
    ),
    primary_key=("id",),
    nullable=frozenset({"coupon"}),
)


class TestInMemoryCatalogStore(CatalogStoreContract):
    @pytest.fixture
    def store(self) -> CatalogStore:
        return InMemoryCatalogStore()


class TestSystemClock(ClockContract):
    @pytest.fixture
    def clock(self) -> Clock:
        return SystemClock()


class TestFakeClock(ClockContract):
    @pytest.fixture
    def clock(self) -> Clock:
        return FakeClock(START, tick=timedelta(seconds=1))


class TestInMemoryEventStore(EventStoreContract):
    @pytest.fixture
    def store(self) -> EventStore:
        return InMemoryEventStore()


class TestInMemoryFindingStore(FindingStoreContract):
    @pytest.fixture
    def store(self) -> FindingStore:
        return InMemoryFindingStore()


class TestInMemoryForecastStore(ForecastStoreContract):
    @pytest.fixture
    def store(self) -> ForecastStore:
        return InMemoryForecastStore()


class TestInMemorySkillStore(SkillStoreContract):
    @pytest.fixture
    def store(self) -> SkillStore:
        return InMemorySkillStore()


class TestFakeLlmClient(LlmClientContract):
    @pytest.fixture
    def client(self) -> LlmClient:
        return FakeLlmClient({"contract": "Hello"})


class TestInMemoryUsageSink(UsageSinkContract):
    @pytest.fixture
    def sink(self) -> UsageSink:
        return InMemoryUsageSink()


class TestInMemoryUserStore(UserStoreContract):
    @pytest.fixture
    def store(self) -> UserStore:
        return InMemoryUserStore()


class TestFakeQueryCompiler(QueryCompilerContract):
    @pytest.fixture
    def compiler(self) -> QueryCompiler:
        return FakeQueryCompiler(
            [
                {"orders.order_status": status, "orders.order_count": count}
                for status, count in (("delivered", 120), ("cancelled", 9), ("returned", 4))
            ]
        )


class TestInMemoryCacheStore(CacheStoreContract):
    @pytest.fixture
    def clock(self) -> FakeClock:
        return FakeClock(START)

    @pytest.fixture
    def cache(self, clock: FakeClock) -> CacheStore:
        return InMemoryCacheStore(clock)

    @pytest.fixture
    def age(self, clock: FakeClock) -> Age:
        async def forward(seconds: float) -> None:
            clock.advance(timedelta(seconds=seconds))

        return forward


class TestInMemoryVectorStore(VectorStoreContract):
    @pytest.fixture
    def store(self) -> VectorStore:
        return InMemoryVectorStore()


class TestInMemorySourceAdapter(SourceAdapterContract):
    @pytest.fixture
    def adapter(self) -> SourceAdapter:
        log = [
            QueryLogEntry(statement="SELECT 2", executed_at=START, duration_ms=3),
            QueryLogEntry(
                statement="SELECT 1", executed_at=START - timedelta(days=1), duration_ms=5
            ),
        ]
        return InMemorySourceAdapter("dw_ch", [ORDERS], clock=FakeClock(START), query_log=log)

    @pytest.fixture
    def seeded_ref(self) -> ObjectRef:
        return ObjectRef(namespace="main", name="sz_shipment")

    @pytest.fixture
    def select_query(self) -> CompiledQuery:
        return CompiledQuery(
            engine="memory",
            statement="SELECT city, SUM(amount) AS revenue FROM sz_shipment "
            "WHERE amount > :floor GROUP BY city ORDER BY city",
            parameters={"floor": 100},
        )

    @pytest.fixture
    def expected_rows(self) -> tuple[tuple[object, ...], ...]:
        return (("Mumbai", 800.5), ("Pune", 1650.0))

    @pytest.fixture
    def write_query(self) -> CompiledQuery:
        return CompiledQuery(engine="memory", statement="DELETE FROM sz_shipment")


class TestInMemorySemanticStore(SemanticStoreContract):
    @pytest.fixture
    def store(self) -> SemanticStore:
        return InMemorySemanticStore()


class TestInMemoryAuditLog(AuditLogContract):
    @pytest.fixture
    def log(self) -> AuditLog:
        return InMemoryAuditLog()
