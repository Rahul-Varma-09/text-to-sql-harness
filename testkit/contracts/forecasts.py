"""Contract for the ForecastStore port (P8.8): runs kept whole, the latest per spec found,
nothing overwritten."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from harness.core import ConflictError, ForecastStore, StoredForecast

NOW = datetime(2026, 12, 7, 4, 0, tzinfo=UTC)


def run(spec_id: str = "weekly-revenue", *, age_h: float = 0, **doc: object) -> StoredForecast:
    return StoredForecast(
        run_id=uuid4(),
        spec_id=spec_id,
        version=f"{spec_id}@v1",
        published_at=NOW - timedelta(hours=age_h),
        document={"spec_id": spec_id, "nodes": [{"point": [1.5, 2.25]}], **doc},  # type: ignore[dict-item]
    )


class ForecastStoreContract:
    @pytest.fixture
    def store(self) -> ForecastStore:
        raise NotImplementedError

    async def test_nothing_published_yet(self, store: ForecastStore) -> None:
        assert await store.latest("weekly-revenue") is None
        assert await store.summaries() == []
        assert await store.history("weekly-revenue", limit=5) == []

    async def test_a_run_comes_back_whole(self, store: ForecastStore) -> None:
        saved = run(note="ünïcode ₹")
        await store.save(saved)
        assert await store.latest("weekly-revenue") == saved

    async def test_the_latest_run_wins(self, store: ForecastStore) -> None:
        old, new = run(age_h=24), run()
        await store.save(new)
        await store.save(old)  # stored later, published earlier
        latest = await store.latest("weekly-revenue")
        assert latest is not None
        assert latest.run_id == new.run_id
        assert [s.run_id for s in await store.history("weekly-revenue", limit=5)] == [
            new.run_id,
            old.run_id,
        ]
        assert [s.run_id for s in await store.history("weekly-revenue", limit=1)] == [new.run_id]

    async def test_summaries_give_each_specs_latest(self, store: ForecastStore) -> None:
        a_old, a_new, b = run("a", age_h=5), run("a"), run("b", age_h=1)
        for r in (a_old, a_new, b):
            await store.save(r)
        summaries = await store.summaries()
        assert [(s.spec_id, s.run_id) for s in summaries] == [("a", a_new.run_id), ("b", b.run_id)]
        assert summaries[0].published_at == a_new.published_at

    async def test_a_run_is_never_overwritten(self, store: ForecastStore) -> None:
        saved = run()
        await store.save(saved)
        with pytest.raises(ConflictError):
            await store.save(saved.model_copy(update={"document": {}}))
        assert await store.latest("weekly-revenue") == saved
