"""Contract for the SourceAdapter port.

Subclasses provide the adapter plus engine-specific fixtures: an object known to exist, a
read query returning at least two known rows, and a write statement that must be refused.
"""

from datetime import UTC, datetime

import pytest

from harness.core import (
    AccessDeniedError,
    CompiledQuery,
    ExplainResult,
    ObjectRef,
    Principal,
    PrincipalKind,
    QueryFailedError,
    Role,
    SourceAdapter,
)

EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


class SourceAdapterContract:
    @pytest.fixture
    def adapter(self) -> SourceAdapter:
        raise NotImplementedError("override the `adapter` fixture")

    @pytest.fixture
    def seeded_ref(self) -> ObjectRef:
        raise NotImplementedError("override the `seeded_ref` fixture")

    @pytest.fixture
    def select_query(self) -> CompiledQuery:
        raise NotImplementedError("override `select_query`: a read returning >= 2 rows")

    @pytest.fixture
    def expected_rows(self) -> tuple[tuple[object, ...], ...]:
        raise NotImplementedError("override `expected_rows`: what select_query returns")

    @pytest.fixture
    def write_query(self) -> CompiledQuery:
        raise NotImplementedError("override `write_query`: a write the read-only role refuses")

    @pytest.fixture
    def principal(self) -> Principal:
        return Principal(
            subject_id="contract-user",
            kind=PrincipalKind.USER,
            display_name="Contract",
            roles=frozenset({Role.VIEWER}),
            db_role="harness_ro",
        )

    def test_satisfies_the_port(self, adapter: SourceAdapter) -> None:
        assert isinstance(adapter, SourceAdapter)
        assert adapter.source_id
        assert adapter.engine

    async def test_connection_ok(self, adapter: SourceAdapter) -> None:
        assert (await adapter.test_connection()).ok

    async def test_introspect_finds_seeded_object(
        self, adapter: SourceAdapter, seeded_ref: ObjectRef
    ) -> None:
        objects = await adapter.introspect()
        refs = [o.ref for o in objects]
        assert seeded_ref in refs
        assert len(refs) == len(set(refs))

    async def test_profile_covers_every_column(
        self, adapter: SourceAdapter, seeded_ref: ObjectRef
    ) -> None:
        (obj,) = [o for o in await adapter.introspect() if o.ref == seeded_ref]
        profiles = await adapter.profile(seeded_ref, sample_rows=100)
        assert [p.column for p in profiles] == [c.name for c in obj.columns]
        for profile in profiles:
            assert 0.0 <= profile.null_fraction <= 1.0
            assert profile.sampled_rows <= 100

    async def test_a_column_fully_overlaps_itself(
        self, adapter: SourceAdapter, seeded_ref: ObjectRef
    ) -> None:
        (obj,) = [o for o in await adapter.introspect() if o.ref == seeded_ref]
        column = obj.columns[0].name
        overlap = await adapter.value_overlap(seeded_ref, column, seeded_ref, column, 1000)
        assert overlap.child_distinct > 0
        assert overlap.matched == overlap.child_distinct
        assert overlap.ratio == 1.0
        assert 0 < overlap.sampled_rows <= 1000

    async def test_value_overlap_rejects_unknown_columns(
        self, adapter: SourceAdapter, seeded_ref: ObjectRef
    ) -> None:
        with pytest.raises(QueryFailedError):
            await adapter.value_overlap(
                seeded_ref, "no_such_column", seeded_ref, "no_such_column", 10
            )

    async def test_query_log_respects_since_and_limit(self, adapter: SourceAdapter) -> None:
        entries = await adapter.read_query_log(since=EPOCH, limit=5)
        assert len(entries) <= 5
        assert all(e.executed_at >= EPOCH for e in entries)
        assert [e.executed_at for e in entries] == sorted(e.executed_at for e in entries)

    async def test_execute_returns_expected_rows(
        self,
        adapter: SourceAdapter,
        principal: Principal,
        select_query: CompiledQuery,
        expected_rows: tuple[tuple[object, ...], ...],
    ) -> None:
        result = await adapter.execute(select_query, principal, max_rows=1000, timeout_s=30)
        assert result.rows == expected_rows
        assert not result.truncated
        assert all(len(row) == len(result.columns) for row in result.rows)

    async def test_execute_caps_rows_and_flags_truncation(
        self, adapter: SourceAdapter, principal: Principal, select_query: CompiledQuery
    ) -> None:
        result = await adapter.execute(select_query, principal, max_rows=1, timeout_s=30)
        assert len(result.rows) == 1
        assert result.truncated

    async def test_execute_requires_a_database_role(
        self, adapter: SourceAdapter, principal: Principal, select_query: CompiledQuery
    ) -> None:
        roleless = principal.model_copy(update={"db_role": None})
        with pytest.raises(AccessDeniedError):
            await adapter.execute(select_query, roleless, max_rows=10, timeout_s=30)

    async def test_writes_are_refused(
        self, adapter: SourceAdapter, principal: Principal, write_query: CompiledQuery
    ) -> None:
        with pytest.raises(AccessDeniedError):
            await adapter.execute(write_query, principal, max_rows=10, timeout_s=30)

    async def test_explain(
        self, adapter: SourceAdapter, principal: Principal, select_query: CompiledQuery
    ) -> None:
        assert isinstance(await adapter.explain(select_query, principal), ExplainResult)
