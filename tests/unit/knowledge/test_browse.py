"""CatalogBrowser on seed tables after a real ingestion run: object summaries, one object's
columns with profiles, groups and descriptions, and its joins in both directions."""

from datetime import UTC, datetime, timedelta

import pytest

from harness.core import (
    ArtifactDraft,
    ArtifactStatus,
    CatalogSource,
    FakeClock,
    InMemoryCatalogStore,
    InMemorySourceAdapter,
)
from harness.knowledge import (
    CatalogBrowser,
    ColumnGroupStage,
    IngestionService,
    ObjectNotFoundError,
    ProfileStage,
    RelationshipStage,
    SourceNotInCatalogError,
)
from testkit.seed import fake_tables
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)
SEED = fake_tables(["silver.sz_fc_master", "silver.sz_trip", "silver.sz_vehicle"])


@pytest.fixture
async def browser() -> CatalogBrowser:
    catalog = InMemoryCatalogStore()
    clock = FakeClock(NOW)
    await catalog.upsert_source(
        CatalogSource(
            source_id="dw_ch",
            engine="memory",
            display_name="Warehouse",
            created_at=NOW,
            updated_at=NOW,
        )
    )
    service = IngestionService(
        {"dw_ch": source_settings()},
        catalog,
        lambda sid, _: InMemorySourceAdapter(sid, SEED, clock=clock),
        clock,
        stages=[ProfileStage(1000), ColumnGroupStage(status_max_distinct=50, min_confidence=0.5)],
        source_stages=[
            RelationshipStage(
                overlap_sample_rows=1000,
                min_overlap=0.9,
                min_confidence=0.5,
                query_log_lookback=timedelta(days=30),
                query_log_limit=10,
            )
        ],
        stale_after_s=60,
    )
    await service.run("dw_ch")
    for subject, text in (
        ("silver.sz_trip", "One row per delivery trip."),
        ("silver.sz_trip.vehicle_id", "The vehicle that made the trip."),
    ):
        await catalog.save_artifact(
            ArtifactDraft(
                source_id="dw_ch",
                kind="description",
                subject=subject,
                payload={"text": text},
                status=ArtifactStatus.PROPOSED,
                confidence=0.5,
                updated_by="llm:enrichment",
            ),
            [],
            NOW,
        )
    return CatalogBrowser(catalog)


async def test_object_summaries(browser: CatalogBrowser) -> None:
    objects = {f"{o.namespace}.{o.name}": o for o in await browser.objects("dw_ch")}
    assert list(objects) == ["silver.sz_fc_master", "silver.sz_trip", "silver.sz_vehicle"]
    trip = objects["silver.sz_trip"]
    assert trip.kind == "table"
    assert trip.columns == len(SEED[1].columns)
    assert 0 < trip.grouped_columns < trip.columns
    assert (trip.described_columns, trip.description) == (1, "One row per delivery trip.")
    assert trip.estimated_rows == len(SEED[1].rows)
    assert not trip.removed


async def test_object_detail(browser: CatalogBrowser) -> None:
    trip = await browser.object("dw_ch", "silver", "sz_trip")
    columns = {c.name: c for c in trip.column_views}
    trip_id = columns["trip_id"]
    assert (trip_id.in_primary_key, trip_id.in_sort_key) == (True, False)  # fake: no sort key
    assert trip_id.group is not None
    assert (trip_id.group.group, trip_id.group.status) == ("id", ArtifactStatus.PROPOSED)
    assert trip_id.profile is not None
    assert trip_id.profile.distinct_estimate == len(SEED[1].rows)
    vehicle = columns["vehicle_id"]
    assert vehicle.description is not None
    assert vehicle.description.text == "The vehicle that made the trip."
    assert trip.profiled_at == NOW
    outgoing = {r.subject for r in trip.outgoing}
    assert "silver.sz_trip.vehicle_id->silver.sz_vehicle.vehicle_id" in outgoing
    assert "silver.sz_trip.fc_code->silver.sz_fc_master.fc_code" in outgoing
    joined = next(r for r in trip.outgoing if r.to_object == "silver.sz_vehicle")
    assert (joined.from_column, joined.to_column, joined.cardinality) == (
        "vehicle_id",
        "vehicle_id",
        "many_to_one",
    )
    assert {e.kind for e in joined.evidence} == {"name_match", "value_overlap"}
    fc = await browser.object("dw_ch", "silver", "sz_fc_master")
    assert {r.from_object for r in fc.incoming} == {"silver.sz_trip"}
    assert fc.outgoing == ()


async def test_relationships_and_errors(browser: CatalogBrowser) -> None:
    subjects = [r.subject for r in await browser.relationships("dw_ch")]
    assert subjects == sorted(subjects)
    assert subjects == [
        "silver.sz_trip.fc_code->silver.sz_fc_master.fc_code",
        "silver.sz_trip.vehicle_id->silver.sz_vehicle.vehicle_id",
        "silver.sz_vehicle.current_trip_id->silver.sz_trip.trip_id",  # a suffix match
    ]
    with pytest.raises(ObjectNotFoundError):
        await browser.object("dw_ch", "silver", "nope")
    with pytest.raises(SourceNotInCatalogError):
        await browser.objects("unregistered")


async def test_columns_say_when_numbers_are_stored_as_text(browser: CatalogBrowser) -> None:
    catalog = browser._catalog
    for column, status in (
        ("close_km", ArtifactStatus.REVIEW),
        ("fc_code", ArtifactStatus.REJECTED),
    ):
        await catalog.save_artifact(
            ArtifactDraft(
                source_id="dw_ch",
                kind="numeric_text",
                subject=f"silver.sz_trip.{column}",
                payload={"object": "silver.sz_trip", "column": column},
                status=status,
                confidence=0.9,
                updated_by="rules:column_types",
            ),
            [],
            NOW,
        )
    trip = await browser.object("dw_ch", "silver", "sz_trip")
    flagged = {c.name for c in trip.column_views if c.numbers_as_text}
    assert flagged == {"close_km"}  # a rejected flag means the text type is intended
