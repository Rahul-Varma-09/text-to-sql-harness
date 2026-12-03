"""Contract for the QueryCompiler port. The plan uses starter-model members (``orders``), so
a real compiler runs it against the seed in T3."""

from datetime import date

import pytest

from harness.core import (
    AccessDeniedError,
    DimensionType,
    PlannedMember,
    Principal,
    PrincipalKind,
    QueryCompiler,
    QueryIR,
    QueryPlan,
    Role,
)


def contract_plan(source_engine: str, *, limit: int, fetch_limit: int) -> QueryPlan:
    """Orders counted by status: several statuses exist, so ``limit=1`` must truncate."""
    return QueryPlan(
        ir=QueryIR(metrics=("orders.order_count",), dimensions=("orders.order_status",)),
        source_id="dw_ch",
        source_engine=source_engine,
        members={
            "orders.order_count": PlannedMember(
                ref="orders.order_count", kind="metric", domain="sales"
            ),
            "orders.order_status": PlannedMember(
                ref="orders.order_status",
                kind="dimension",
                type=DimensionType.STRING,
                domain="sales",
            ),
        },
        limit=limit,
        fetch_limit=fetch_limit,
        timezone="UTC",
        today=date(2026, 12, 2),
    )


def principal(db_role: str | None) -> Principal:
    return Principal(
        subject_id="contract-user",
        kind=PrincipalKind.USER,
        display_name="Contract user",
        roles=frozenset({Role.VIEWER}),
        db_role=db_role,
    )


class QueryCompilerContract:
    @pytest.fixture
    def compiler(self) -> QueryCompiler:
        raise NotImplementedError("override the `compiler` fixture")

    @pytest.fixture
    def db_role(self) -> str:
        """A database role the implementation accepts."""
        return "harness_ro"

    @pytest.fixture
    def source_engine(self) -> str:
        return "clickhouse"

    def test_satisfies_the_port(self, compiler: QueryCompiler) -> None:
        assert isinstance(compiler, QueryCompiler)

    async def test_compiles_to_the_sources_dialect(
        self, compiler: QueryCompiler, db_role: str, source_engine: str
    ) -> None:
        plan = contract_plan(source_engine, limit=10, fetch_limit=11)
        compiled = await compiler.compile(plan, principal(db_role))
        assert compiled.engine == source_engine
        assert compiled.statement.strip()
        assert compiled.native is not None

    async def test_refuses_a_principal_without_a_database_role(
        self, compiler: QueryCompiler, source_engine: str
    ) -> None:
        plan = contract_plan(source_engine, limit=10, fetch_limit=11)
        with pytest.raises(AccessDeniedError):
            await compiler.compile(plan, principal(None))
        with pytest.raises(AccessDeniedError):
            await compiler.execute(plan, principal(None))

    async def test_returns_every_selected_member(
        self, compiler: QueryCompiler, db_role: str, source_engine: str
    ) -> None:
        result = await compiler.execute(
            contract_plan(source_engine, limit=50, fetch_limit=51), principal(db_role)
        )
        assert [c.name for c in result.columns] == ["orders.order_status", "orders.order_count"]
        assert result.rows
        assert not result.truncated

    async def test_stops_at_the_limit_and_says_so(
        self, compiler: QueryCompiler, db_role: str, source_engine: str
    ) -> None:
        result = await compiler.execute(
            contract_plan(source_engine, limit=1, fetch_limit=2), principal(db_role)
        )
        assert len(result.rows) == 1
        assert result.truncated
