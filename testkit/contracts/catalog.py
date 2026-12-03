"""Contract for the CatalogStore port."""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest

from harness.core import (
    ArtifactDraft,
    ArtifactStatus,
    CatalogObject,
    CatalogSource,
    CatalogStore,
    ColumnInfo,
    ColumnProfile,
    ConflictError,
    EvidenceItem,
    ForeignKey,
    IngestRun,
    NotFoundError,
    ObjectKind,
    ObjectRef,
    RunStatus,
    SourceObject,
)

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)


def source(source_id: str = "dw_ch") -> CatalogSource:
    return CatalogSource(
        source_id=source_id,
        engine="clickhouse",
        display_name="Warehouse",
        created_at=T0,
        updated_at=T0,
    )


def run(source_id: str = "dw_ch", started: datetime = T0, **changes: Any) -> IngestRun:
    fields: dict[str, Any] = {
        "run_id": f"r-{uuid4().hex[:8]}",
        "source_id": source_id,
        "started_at": started,
    }
    return IngestRun(**(fields | changes))


def obj(
    name: str, run_id: str, *, columns: tuple[str, ...] = ("id",), **changes: Any
) -> CatalogObject:
    fields: dict[str, Any] = {
        "object_id": f"o-{uuid4().hex[:8]}",
        "source_id": "dw_ch",
        "object": SourceObject(
            ref=ObjectRef(namespace="silver", name=name),
            kind=ObjectKind.TABLE,
            columns=tuple(ColumnInfo(name=c, native_type="Int64", nullable=False) for c in columns),
            primary_key=(columns[0],),
            sort_key=columns[:1],
            estimated_rows=100,
        ),
        "object_hash": f"h-{name}-{len(columns)}",
        "first_seen_run": run_id,
        "last_seen_run": run_id,
    }
    return CatalogObject(**(fields | changes))


def evidence(kind: str = "name_similarity", score: float = 0.8, at: datetime = T0) -> EvidenceItem:
    return EvidenceItem(kind=kind, score=score, details={"left": "fc_code"}, observed_at=at)


def draft(**changes: Any) -> ArtifactDraft:
    fields: dict[str, Any] = {
        "source_id": "dw_ch",
        "kind": "relationship",
        "subject": "sz_shipment.fc_code->sz_fc_master.fc_code",
        "payload": {"from": "sz_shipment.fc_code", "to": "sz_fc_master.fc_code"},
        "confidence": 0.8,
        "updated_by": "ingest",
    }
    return ArtifactDraft(**(fields | changes))


class CatalogStoreContract:
    @pytest.fixture
    def store(self) -> CatalogStore:
        raise NotImplementedError("override the `store` fixture")

    @pytest.fixture
    async def seeded(self, store: CatalogStore) -> CatalogStore:
        await store.upsert_source(source())
        return store

    def test_satisfies_the_port(self, store: CatalogStore) -> None:
        assert isinstance(store, CatalogStore)

    # ---------------------------------------------------------------- sources and runs

    async def test_sources_upsert_keeps_created_at(self, store: CatalogStore) -> None:
        await store.upsert_source(source("dw_ch"))
        await store.upsert_source(source("ops_pg"))
        later = T0 + timedelta(days=1)
        renamed = source("dw_ch").model_copy(
            update={"display_name": "Warehouse CH", "created_at": later, "updated_at": later}
        )
        await store.upsert_source(renamed)
        stored = await store.get_source("dw_ch")
        assert stored is not None
        assert (stored.display_name, stored.created_at, stored.updated_at) == (
            "Warehouse CH",
            T0,
            later,
        )
        assert [s.source_id for s in await store.list_sources()] == ["dw_ch", "ops_pg"]
        assert await store.get_source("missing") is None

    async def test_runs(self, seeded: CatalogStore) -> None:
        first = run(started=T0)
        second = run(started=T0 + timedelta(hours=1))
        await seeded.add_run(first)
        await seeded.add_run(second)
        with pytest.raises(ConflictError):
            await seeded.add_run(first)
        with pytest.raises(NotFoundError):
            await seeded.add_run(run(source_id="nope"))
        done = first.model_copy(
            update={
                "status": RunStatus.SUCCEEDED,
                "finished_at": T0 + timedelta(minutes=5),
                "schema_hash": "abc",
                "stats": {"objects": 20, "llm_calls": 0},
            }
        )
        await seeded.update_run(done)
        assert await seeded.get_run(first.run_id) == done
        latest = await seeded.latest_run("dw_ch")
        assert latest is not None
        assert latest.run_id == second.run_id
        assert await seeded.latest_run("dw_ch", RunStatus.SUCCEEDED) == done
        assert await seeded.latest_run("other") is None
        with pytest.raises(NotFoundError):
            await seeded.update_run(run())

    # ---------------------------------------------------------------- objects and profiles

    async def test_put_object_keeps_identity_and_first_seen(self, seeded: CatalogStore) -> None:
        r1, r2 = run(), run(started=T0 + timedelta(hours=1))
        await seeded.add_run(r1)
        await seeded.add_run(r2)
        original = await seeded.put_object(obj("sz_shipment", r1.run_id))
        changed = await seeded.put_object(
            obj("sz_shipment", r2.run_id, columns=("id", "city"), first_seen_run=r2.run_id)
        )
        assert changed.object_id == original.object_id
        assert changed.first_seen_run == r1.run_id
        assert changed.last_seen_run == r2.run_id
        stored = await seeded.get_object("dw_ch", ObjectRef(namespace="silver", name="sz_shipment"))
        assert stored == changed
        assert [c.name for c in stored.object.columns] == ["id", "city"]

    async def test_list_and_remove_objects(self, seeded: CatalogStore) -> None:
        r1 = run()
        await seeded.add_run(r1)
        for name in ("sz_trip", "sz_shipment", "sz_fc_master"):
            await seeded.put_object(obj(name, r1.run_id))
        names = [o.object.ref.name for o in await seeded.list_objects("dw_ch")]
        assert names == ["sz_fc_master", "sz_shipment", "sz_trip"]
        gone = ObjectRef(namespace="silver", name="sz_trip")
        assert await seeded.mark_removed("dw_ch", [gone], r1.run_id) == 1
        assert await seeded.mark_removed("dw_ch", [gone], r1.run_id) == 0
        assert [o.object.ref.name for o in await seeded.list_objects("dw_ch")] == [
            "sz_fc_master",
            "sz_shipment",
        ]
        everything = await seeded.list_objects("dw_ch", include_removed=True)
        assert [o.removed_in_run for o in everything if o.object.ref.name == "sz_trip"] == [
            r1.run_id
        ]

    async def test_object_needs_a_known_source(self, store: CatalogStore) -> None:
        with pytest.raises(NotFoundError):
            await store.put_object(obj("sz_shipment", "r-x"))

    async def test_objects_keep_every_field(self, seeded: CatalogStore) -> None:
        """What a source reports comes back unchanged: a store that drops a field (it once
        dropped ``engine`` and ``foreign_keys``) breaks whatever reads it later."""
        r1 = run()
        await seeded.add_run(r1)
        detailed = SourceObject(
            ref=ObjectRef(namespace="silver", name="sz_trip"),
            kind=ObjectKind.TABLE,
            columns=(
                ColumnInfo(name="trip_id", native_type="String", nullable=False, comment="key"),
                ColumnInfo(name="fc_code", native_type="Nullable(String)", nullable=True),
            ),
            primary_key=("trip_id",),
            sort_key=("trip_id", "fc_code"),
            partition_key=("toYYYYMM(started_at)",),
            foreign_keys=(
                ForeignKey(
                    columns=("fc_code",),
                    references=ObjectRef(namespace="silver", name="sz_fc_master"),
                    referenced_columns=("fc_code",),
                ),
            ),
            estimated_rows=90,
            comment="One row per trip.",
            engine="ReplacingMergeTree",
        )
        stored = await seeded.put_object(obj("sz_trip", r1.run_id, object=detailed))
        found = await seeded.get_object("dw_ch", detailed.ref)
        assert found is not None
        assert found.object == detailed
        assert stored.object == detailed
        (listed,) = [o for o in await seeded.list_objects("dw_ch") if o.object.ref == detailed.ref]
        assert listed.object == detailed

    async def test_profiles_replace_previous(self, seeded: CatalogStore) -> None:
        r1 = run()
        await seeded.add_run(r1)
        stored = await seeded.put_object(obj("sz_shipment", r1.run_id, columns=("id", "city")))
        first = [
            ColumnProfile(column="id", null_fraction=0.0, distinct_estimate=100, sampled_rows=100),
            ColumnProfile(
                column="city",
                null_fraction=0.1,
                distinct_estimate=20,
                min_value="Agra",
                max_value="Surat",
                top_values=(("Pune", 30), ("Mumbai", 25)),
                sampled_rows=100,
            ),
        ]
        await seeded.put_profiles(stored.object_id, r1.run_id, first, T0)
        profiles = await seeded.get_profiles(stored.object_id)
        assert [p.profile.column for p in profiles] == ["city", "id"]
        assert profiles[0].profile == first[1]
        assert profiles[0].run_id == r1.run_id
        await seeded.put_profiles(stored.object_id, r1.run_id, first[:1], T0)
        assert [p.profile.column for p in await seeded.get_profiles(stored.object_id)] == ["id"]
        assert list(await seeded.get_profiles("o-unknown")) == []
        with pytest.raises(NotFoundError):
            await seeded.put_profiles("o-unknown", r1.run_id, first, T0)

    # ---------------------------------------------------------------- artifacts

    async def test_first_save_is_version_one(self, seeded: CatalogStore) -> None:
        artifact = await seeded.save_artifact(draft(), [evidence()], T0)
        assert (artifact.version, artifact.status, artifact.created_at) == (
            1,
            ArtifactStatus.PROPOSED,
            T0,
        )
        assert await seeded.get_artifact(artifact.artifact_id) == artifact
        found = await seeded.find_artifact("dw_ch", "relationship", draft().subject)
        assert found == artifact

    async def test_same_content_is_not_a_new_version(self, seeded: CatalogStore) -> None:
        first = await seeded.save_artifact(draft(), [evidence()], T0)
        # the same evidence observed later, in another order, is the same content
        again = await seeded.save_artifact(
            draft(updated_by="ingest-2"),
            [evidence(at=T0 + timedelta(days=1))],
            T0 + timedelta(days=1),
        )
        assert again == first
        assert len(await seeded.artifact_history(first.artifact_id)) == 1

    async def test_changes_create_versions_with_history(self, seeded: CatalogStore) -> None:
        v1 = await seeded.save_artifact(draft(), [evidence()], T0)
        later = T0 + timedelta(hours=2)
        v2 = await seeded.save_artifact(
            draft(confidence=0.95), [evidence(), evidence("value_overlap", 0.9)], later
        )
        v3 = await seeded.save_artifact(
            draft(
                confidence=0.95,
                status=ArtifactStatus.APPROVED,
                updated_by="steward",
                reason="checked",
            ),
            [evidence(), evidence("value_overlap", 0.9)],
            later + timedelta(hours=1),
        )
        assert [v.version for v in (v1, v2, v3)] == [1, 2, 3]
        assert v3.artifact_id == v1.artifact_id
        assert (v3.created_at, v3.updated_by) == (T0, "steward")
        history = await seeded.artifact_history(v1.artifact_id)
        assert [h.version for h in history] == [1, 2, 3]
        assert [len(h.evidence) for h in history] == [1, 2, 2]
        assert history[2].reason == "checked"
        assert history[2].status is ArtifactStatus.APPROVED
        assert history[1].evidence[1].kind == "value_overlap"

    async def test_latest_evidence_is_the_current_versions(self, seeded: CatalogStore) -> None:
        first = await seeded.save_artifact(draft(subject="a"), [evidence()], T0)
        await seeded.save_artifact(
            draft(subject="a", confidence=0.9),
            [evidence(), evidence("value_overlap", 0.95)],
            T0 + timedelta(hours=1),
        )
        bare = await seeded.save_artifact(draft(kind="column_group", subject="money"), [], T0)
        latest = await seeded.latest_evidence("dw_ch")
        assert set(latest) == {first.artifact_id, bare.artifact_id}
        assert [(e.kind, e.score) for e in latest[first.artifact_id]] == [
            ("name_similarity", 0.8),
            ("value_overlap", 0.95),
        ]
        assert list(latest[bare.artifact_id]) == []
        only = await seeded.latest_evidence("dw_ch", kind="column_group")
        assert set(only) == {bare.artifact_id}
        assert await seeded.latest_evidence("ops_pg") == {}

    async def test_list_artifacts_filters_and_orders(self, seeded: CatalogStore) -> None:
        await seeded.save_artifact(draft(subject="b"), [evidence()], T0)
        await seeded.save_artifact(
            draft(subject="a", status=ArtifactStatus.REVIEW), [evidence()], T0
        )
        await seeded.save_artifact(draft(kind="column_group", subject="money"), [], T0)
        all_ = await seeded.list_artifacts("dw_ch")
        assert [(a.kind, a.subject) for a in all_] == [
            ("column_group", "money"),
            ("relationship", "a"),
            ("relationship", "b"),
        ]
        rel = await seeded.list_artifacts("dw_ch", kind="relationship")
        assert [a.subject for a in rel] == ["a", "b"]
        review = await seeded.list_artifacts("dw_ch", status=ArtifactStatus.REVIEW)
        assert [a.subject for a in review] == ["a"]
        assert list(await seeded.list_artifacts("other")) == []

    async def test_artifact_needs_a_known_source(self, store: CatalogStore) -> None:
        with pytest.raises(NotFoundError):
            await store.save_artifact(draft(), [], T0)

    async def test_unknown_artifact(self, store: CatalogStore) -> None:
        assert await store.get_artifact("a-missing") is None
        assert list(await store.artifact_history("a-missing")) == []
