"""RelationshipStage inside real ingestion runs on seed tables (masters, their working
copies and children from the silver layer): every known join found, data re-checked only
where something changed, stale relationships hidden, reviewed decisions kept, and a failed
run's source stages retried."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from harness.config import SourceSettings
from harness.core import (
    ArtifactDraft,
    ArtifactStatus,
    CatalogObject,
    CatalogSource,
    FakeClock,
    FakeTable,
    InMemoryCatalogStore,
    InMemorySourceAdapter,
    ObjectRef,
    RunStatus,
    SourceAdapter,
)
from harness.knowledge import (
    IngestionService,
    ProfileStage,
    RelationshipStage,
    SourceStage,
    StageContext,
)
from testkit.seed import alias_joins, fake_tables, relationships
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)
SUBSET = (
    "silver.sz_fc_master",
    "silver.sz_fc_master_test",
    "silver.sz_employee",
    "silver.sz_employee_temp",
    "silver.sz_employee_shift",
    "silver.sz_employee_roster",
    "silver.sz_trip",
    "silver.sz_trip_temp",
    "silver.sz_vehicle",
    "silver.sz_driver",
    "silver.sz_region",
    "silver.sz_boxes",
)
SEED = fake_tables(SUBSET)  # built once, outside the per-test timeout
KNOWN = [r for r in relationships() if r.table in SUBSET and r.ref_table in SUBSET]
ALIASED = {r.subject for r in alias_joins() if r.table in SUBSET and r.ref_table in SUBSET}
"""Raw-layer spellings of a key (sz_boxes.fccode -> fc_code): found by name too, since names
are compared regardless of naming style."""
TRUTH = {r.subject for r in KNOWN} | ALIASED


def _declared(tables: list[FakeTable]) -> list[FakeTable]:
    """The same tables with every known join declared as a foreign key (as Postgres would)."""
    keys: dict[str, list[tuple[tuple[str, ...], str, tuple[str, ...]]]] = {}
    for r in KNOWN:
        keys.setdefault(r.table, []).append(((r.column,), r.ref_table, (r.ref_column,)))
    return [replace(t, foreign_keys=tuple(keys.get(f"{t.namespace}.{t.name}", ()))) for t in tables]


def _settings() -> SourceSettings:
    return source_settings()


def _stage() -> RelationshipStage:
    return RelationshipStage(
        overlap_sample_rows=10_000,
        min_overlap=0.9,
        min_confidence=0.5,
        query_log_lookback=timedelta(days=30),
        query_log_limit=100,
    )


class Lab:
    def __init__(self, *, declare: bool = False, extra: Sequence[SourceStage] = ()) -> None:
        self.tables = _declared(list(SEED)) if declare else list(SEED)
        self.catalog = InMemoryCatalogStore()
        self.clock = FakeClock(NOW)
        self.service = IngestionService(
            {"dw_ch": _settings()},
            self.catalog,
            self._adapter,
            self.clock,
            stages=[ProfileStage(500)],
            source_stages=[*extra, _stage()],
            stale_after_s=60,
        )

    def _adapter(self, source_id: str, settings: SourceSettings) -> SourceAdapter:
        return InMemorySourceAdapter(source_id, list(self.tables), clock=self.clock)

    async def start(self) -> Lab:
        await self.catalog.upsert_source(
            CatalogSource(
                source_id="dw_ch",
                engine="memory",
                display_name="Warehouse",
                created_at=NOW,
                updated_at=NOW,
            )
        )
        return self

    async def found(self) -> dict[str, tuple[ArtifactStatus, int]]:
        return {
            a.subject: (a.status, a.version)
            for a in await self.catalog.list_artifacts("dw_ch", kind="relationship")
        }

    def table(self, name: str) -> FakeTable:
        return next(t for t in self.tables if f"{t.namespace}.{t.name}" == name)

    def replace(self, table: FakeTable) -> None:
        self.tables = [table if t.ref == table.ref else t for t in self.tables]


@pytest.fixture
async def lab() -> Lab:
    return await Lab().start()


async def test_finds_every_seed_relationship_without_declared_keys(lab: Lab) -> None:
    summary = await lab.service.run("dw_ch")
    found = await lab.found()
    assert set(found) == TRUTH  # recall and precision 1.0
    assert all(status is ArtifactStatus.PROPOSED for status, _ in found.values())
    assert summary.run.stats["overlap_checks"] == len(TRUTH)
    assert summary.run.stats["llm_calls"] == 0


async def test_declared_keys_are_evidence_too() -> None:
    lab = await Lab(declare=True).start()
    await lab.service.run("dw_ch")
    for artifact in await lab.catalog.list_artifacts("dw_ch", kind="relationship"):
        (revision,) = await lab.catalog.artifact_history(artifact.artifact_id)
        kinds = {e.kind for e in revision.evidence}
        if artifact.subject in ALIASED:  # not declared: found by its name in another style
            assert "name_match" in kinds
            continue
        assert "declared_fk" in kinds
        assert artifact.confidence is not None
        assert artifact.confidence >= 0.95


async def test_re_runs_reuse_data_evidence_and_create_no_versions(lab: Lab) -> None:
    await lab.service.run("dw_ch")
    before = await lab.found()
    quiet = await lab.service.run("dw_ch")
    assert "overlap_checks" not in quiet.run.stats  # nothing changed: stage didn't run
    forced = await lab.service.run("dw_ch", force=True)
    assert forced.run.stats["overlap_checks"] == len(TRUTH)  # force re-measures everything
    assert await lab.found() == before


async def test_only_pairs_touching_a_changed_object_are_re_measured(lab: Lab) -> None:
    await lab.service.run("dw_ch")
    vehicle = lab.table("silver.sz_vehicle")
    lab.replace(
        replace(
            vehicle,
            columns=(*vehicle.columns, ("note", "String")),
            rows=tuple((*row, None) for row in vehicle.rows),
            nullable=vehicle.nullable | {"note"},
        )
    )
    summary = await lab.service.run("dw_ch")
    assert summary.changed == ("silver.sz_vehicle",)
    touching = {s for s in TRUTH if "silver.sz_vehicle." in s}
    assert touching
    assert summary.run.stats["overlap_checks"] == len(touching)
    assert set(await lab.found()) == TRUTH


async def test_a_dropped_column_hides_its_relationship(lab: Lab) -> None:
    await lab.service.run("dw_ch")
    trip = lab.table("silver.sz_trip")
    keep = [i for i, (name, _) in enumerate(trip.columns) if name != "vehicle_id"]
    lab.replace(
        replace(
            trip,
            columns=tuple(trip.columns[i] for i in keep),
            rows=tuple(tuple(row[i] for i in keep) for row in trip.rows),
        )
    )
    subject = "silver.sz_trip.vehicle_id->silver.sz_vehicle.vehicle_id"
    summary = await lab.service.run("dw_ch")
    found = await lab.found()
    assert found[subject] == (ArtifactStatus.HIDDEN, 2)
    assert summary.run.stats["relationships_hidden"] == 1
    hidden = await lab.catalog.find_artifact("dw_ch", "relationship", subject)
    assert hidden is not None
    history = await lab.catalog.artifact_history(hidden.artifact_id)
    assert history[-1].reason.startswith("the evidence no longer supports")


async def test_a_reviewed_decision_survives_a_forced_re_run(lab: Lab) -> None:
    await lab.service.run("dw_ch")
    subject = "silver.sz_trip.fc_code->silver.sz_fc_master.fc_code"
    current = await lab.catalog.find_artifact("dw_ch", "relationship", subject)
    assert current is not None
    await lab.catalog.save_artifact(
        ArtifactDraft(
            source_id="dw_ch",
            kind="relationship",
            subject=subject,
            payload=current.payload,
            status=ArtifactStatus.APPROVED,
            confidence=current.confidence,
            updated_by="steward",
        ),
        (await lab.catalog.artifact_history(current.artifact_id))[-1].evidence,
        NOW,
    )
    await lab.service.run("dw_ch", force=True)
    assert (await lab.found())[subject] == (ArtifactStatus.APPROVED, 2)


class _FailsOnce:
    name = "flaky"
    every_run = False

    def __init__(self) -> None:
        self.calls: list[frozenset[ObjectRef] | None] = []

    async def run(
        self,
        context: StageContext,
        objects: Sequence[CatalogObject],
        changed: frozenset[ObjectRef] | None,
    ) -> None:
        self.calls.append(changed)
        if len(self.calls) == 1:
            raise RuntimeError("boom")


async def test_source_stages_are_retried_after_a_failed_run() -> None:
    flaky = _FailsOnce()
    lab = await Lab(extra=[flaky]).start()
    with pytest.raises(RuntimeError):
        await lab.service.run("dw_ch")
    assert (await lab.catalog.latest_run("dw_ch")).status is RunStatus.FAILED  # type: ignore[union-attr]
    first = flaky.calls[0]
    assert first is not None
    assert len(first) == len(SUBSET)  # everything new

    lab.clock.advance(timedelta(minutes=1))  # runs are told apart by start time
    retried = await lab.service.run("dw_ch")  # no object changed, but the last run failed
    assert retried.processed == ()
    assert flaky.calls[1] is None  # treat everything as changed
    assert set(await lab.found()) == TRUTH

    lab.clock.advance(timedelta(minutes=1))
    await lab.service.run("dw_ch")
    assert len(flaky.calls) == 2  # succeeded last time and nothing changed: not run


async def test_joins_are_found_whatever_the_naming_style() -> None:
    codes = tuple(f"FC{i:03d}" for i in range(1, 21))
    master = FakeTable(
        namespace="silver",
        name="sz_fc_master",
        columns=(("fc_code", "String"), ("fc_name", "String")),
        rows=tuple((c, f"Centre {c}") for c in codes),
        primary_key=("fc_code",),
    )
    children = [
        FakeTable(
            namespace="silver",
            name=table,
            columns=((column, "String"), ("qty", "Int32")),
            rows=tuple((codes[i % len(codes)], i) for i in range(40)),
        )
        for table, column in (
            ("sz_snake", "fc_code"),
            ("sz_camel", "fcCode"),
            ("sz_upper", "FC_CODE"),
            ("sz_glued", "fccode"),
            ("sz_glued_prefix", "homefccode"),  # ends with the key: a suffix match
        )
    ]
    lab = await Lab().start()
    lab.tables = [master, *children]
    await lab.service.run("dw_ch")
    found = set(await lab.found())
    assert found == {
        "silver.sz_snake.fc_code->silver.sz_fc_master.fc_code",
        "silver.sz_camel.fcCode->silver.sz_fc_master.fc_code",
        "silver.sz_upper.FC_CODE->silver.sz_fc_master.fc_code",
        "silver.sz_glued.fccode->silver.sz_fc_master.fc_code",
        "silver.sz_glued_prefix.homefccode->silver.sz_fc_master.fc_code",
    }
    glued = await lab.catalog.find_artifact(
        "dw_ch", "relationship", "silver.sz_glued.fccode->silver.sz_fc_master.fc_code"
    )
    assert glued is not None
    (revision,) = await lab.catalog.artifact_history(glued.artifact_id)
    detail = next(e.details["detail"] for e in revision.evidence if e.kind == "name_match")
    assert detail == "fccode is sz_fc_master's key (spelled fc_code there)"
