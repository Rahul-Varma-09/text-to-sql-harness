"""Contract for the VectorStore port."""

from uuid import uuid4

import pytest

from harness.core import VectorDocument, VectorStore

DOCS = (
    VectorDocument(id="rev", text="monthly revenue by city and store", metadata={"level": 1}),
    VectorDocument(id="att", text="employee attendance register by shift", metadata={"level": 1}),
    VectorDocument(id="disc", text="discount rate on orders by city", metadata={"level": 2}),
)


class VectorStoreContract:
    @pytest.fixture
    def store(self) -> VectorStore:
        raise NotImplementedError("override the `store` fixture")

    @pytest.fixture
    def collection(self) -> str:
        """A fresh collection name, so suites can share one real vector store."""
        return f"contract_{uuid4().hex[:12]}"

    @pytest.fixture
    async def seeded(self, store: VectorStore, collection: str) -> VectorStore:
        await store.upsert(collection, DOCS)
        return store

    def test_satisfies_the_port(self, store: VectorStore) -> None:
        assert isinstance(store, VectorStore)

    async def test_most_relevant_first(self, seeded: VectorStore, collection: str) -> None:
        hits = await seeded.search(collection, "revenue by store", top_k=3)
        assert hits[0].id == "rev"
        assert [h.score for h in hits] == sorted((h.score for h in hits), reverse=True)

    async def test_top_k_caps_results(self, seeded: VectorStore, collection: str) -> None:
        assert len(await seeded.search(collection, "by city", top_k=2)) <= 2

    async def test_hits_carry_text_and_metadata(self, seeded: VectorStore, collection: str) -> None:
        hit = (await seeded.search(collection, "employee attendance", top_k=1))[0]
        assert (hit.id, hit.text, hit.metadata) == ("att", DOCS[1].text, {"level": 1})

    async def test_filters_match_metadata(self, seeded: VectorStore, collection: str) -> None:
        hits = await seeded.search(collection, "revenue by city", top_k=3, filters={"level": 2})
        assert [h.id for h in hits] == ["disc"]

    async def test_upsert_replaces_by_id(self, seeded: VectorStore, collection: str) -> None:
        await seeded.upsert(collection, [VectorDocument(id="rev", text="gross margin trend")])
        hits = await seeded.search(collection, "gross margin trend", top_k=3)
        assert hits[0].id == "rev"
        assert hits[0].text == "gross margin trend"
        assert [h.id for h in hits].count("rev") == 1

    async def test_delete_removes(self, seeded: VectorStore, collection: str) -> None:
        await seeded.delete(collection, ["rev", "missing-id"])
        hits = await seeded.search(collection, "monthly revenue by city", top_k=3)
        assert "rev" not in {h.id for h in hits}

    async def test_collections_are_isolated(self, seeded: VectorStore, collection: str) -> None:
        other = f"{collection}_other"
        await seeded.upsert(other, [VectorDocument(id="x", text="monthly revenue")])
        hits = await seeded.search(collection, "monthly revenue", top_k=5)
        assert "x" not in {h.id for h in hits}

    async def test_ping_says_what_answered(self, store: VectorStore) -> None:
        assert (await store.ping()).strip()

    async def test_ids_list_what_is_there(self, seeded: VectorStore, collection: str) -> None:
        assert await seeded.ids(collection) == {"rev", "att", "disc"}
        await seeded.delete(collection, ["att"])
        assert await seeded.ids(collection) == {"rev", "disc"}
        assert await seeded.ids(f"{collection}_missing") == frozenset()

    async def test_empty_collection_returns_nothing(
        self, store: VectorStore, collection: str
    ) -> None:
        assert list(await store.search(collection, "anything", top_k=3)) == []

    async def test_filters_match_every_scalar_type(
        self, store: VectorStore, collection: str
    ) -> None:
        await store.upsert(
            collection,
            [
                VectorDocument(
                    id="a", text="order value", metadata={"s": "x", "i": 1, "f": 0.5, "b": True}
                ),
                VectorDocument(
                    id="b", text="order value", metadata={"s": "y", "i": 2, "f": 1.5, "b": False}
                ),
            ],
        )
        for key, value in (("s", "y"), ("i", 2), ("f", 1.5), ("b", False)):
            hits = await store.search(collection, "order value", top_k=5, filters={key: value})
            assert [h.id for h in hits] == ["b"], key
