"""ColumnGroupStage inside real ingestion runs on seed tables (the warehouse's real columns):
artifacts with evidence, no churn on re-runs, hidden when a column stops matching, reviewed
decisions kept."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.config import SourceSettings
from harness.core import (
    ArtifactDraft,
    ArtifactStatus,
    CatalogSource,
    FakeClock,
    FakeTable,
    InMemoryCatalogStore,
    InMemorySourceAdapter,
    SourceAdapter,
)
from harness.knowledge import ColumnGroupStage, IngestionService, ProfileStage, load_glossary
from testkit.seed import fake_tables
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)
REPO = Path(__file__).resolve().parents[3]
SEED = fake_tables(
    ["silver.order_summary", "silver.customer_master", "silver.sz_trip", "silver.sz_fc_master"]
)  # built once, outside the per-test timeout


class Lab:
    def __init__(self) -> None:
        self.tables = list(SEED)
        self.catalog = InMemoryCatalogStore()
        self.clock = FakeClock(NOW)
        self.service = IngestionService(
            {"dw_ch": source_settings()},
            self.catalog,
            self._adapter,
            self.clock,
            stages=[
                ProfileStage(500),
                ColumnGroupStage(status_max_distinct=50, min_confidence=0.5),
            ],
            stale_after_s=60,
        )

    def _adapter(self, source_id: str, settings: SourceSettings) -> SourceAdapter:
        return InMemorySourceAdapter(source_id, list(self.tables), clock=self.clock)

    async def groups(self) -> dict[str, tuple[str, ArtifactStatus, int]]:
        artifacts = await self.catalog.list_artifacts("dw_ch", kind="column_group")
        return {a.subject: (str(a.payload["group"]), a.status, a.version) for a in artifacts}

    def replace(self, table: FakeTable) -> None:
        self.tables = [table if t.ref == table.ref else t for t in self.tables]


@pytest.fixture
async def lab() -> Lab:
    lab = Lab()
    await lab.catalog.upsert_source(
        CatalogSource(
            source_id="dw_ch",
            engine="memory",
            display_name="Warehouse",
            created_at=NOW,
            updated_at=NOW,
        )
    )
    return lab


async def test_first_run_groups_columns_with_evidence(lab: Lab) -> None:
    summary = await lab.service.run("dw_ch")
    groups = await lab.groups()
    assert groups["silver.order_summary.total_amount"] == ("money", ArtifactStatus.PROPOSED, 1)
    assert groups["silver.order_summary.order_value"][0] == "money"
    assert groups["silver.order_summary.order_id"][0] == "id"
    assert groups["silver.sz_trip.fc_code"][0] == "id"  # a business key named *_code
    assert groups["silver.order_summary.crm_loaded_at"][0] == "audit"  # system-prefixed
    assert groups["silver.order_summary.order_status"][0] == "status"
    assert groups["silver.customer_master.email"][0] == "attribute"
    assert groups["silver.customer_master.total_orders"][0] == "measure"  # a count, not money
    assert summary.run.stats["grouped"] == len(groups)
    columns = sum(len(t.columns) for t in lab.tables)
    assert summary.run.stats["ungrouped"] == columns - len(groups)
    assert summary.run.stats["llm_calls"] == 0

    artifact = await lab.catalog.find_artifact(
        "dw_ch", "column_group", "silver.order_summary.order_status"
    )
    assert artifact is not None
    (revision,) = await lab.catalog.artifact_history(artifact.artifact_id)
    assert [e.kind for e in revision.evidence] == ["status_name", "status_type", "low_cardinality"]
    assert revision.evidence[2].details["detail"] == "4 distinct values (at most 50)"
    assert revision.evidence[0].run_id == summary.run.run_id


async def test_re_runs_do_not_create_versions(lab: Lab) -> None:
    await lab.service.run("dw_ch")
    before = await lab.groups()
    await lab.service.run("dw_ch", force=True)  # every object re-processed, same conclusions
    assert await lab.groups() == before


async def test_a_column_that_stops_matching_is_hidden_not_deleted(lab: Lab) -> None:
    await lab.service.run("dw_ch")
    before = {k for k in await lab.groups() if k.startswith("silver.order_summary.")}
    lab.replace(
        FakeTable(
            namespace="silver",
            name="order_summary",
            # an array of anything is no group's: total_amount stops matching altogether
            columns=(("order_id", "String"), ("total_amount", "Array")),
            rows=(("ORD00001", "[]"),),
        )
    )
    summary = await lab.service.run("dw_ch")
    groups = await lab.groups()
    orders = {k: v for k, v in groups.items() if k.startswith("silver.order_summary.")}
    assert orders["silver.order_summary.total_amount"] == ("money", ArtifactStatus.HIDDEN, 2)
    # still an id, but no longer a primary key: lower confidence is a new version
    assert orders["silver.order_summary.order_id"] == ("id", ArtifactStatus.PROPOSED, 2)
    dropped = before - {"silver.order_summary.order_id", "silver.order_summary.total_amount"}
    assert all(orders[k][1] is ArtifactStatus.HIDDEN for k in dropped)
    assert summary.run.stats["groups_hidden"] == len(dropped) + 1
    hidden = await lab.catalog.find_artifact(
        "dw_ch", "column_group", "silver.order_summary.total_amount"
    )
    assert hidden is not None
    history = await lab.catalog.artifact_history(hidden.artifact_id)
    assert history[-1].reason.startswith("the column no longer matches")


async def test_a_reviewed_decision_survives_a_forced_re_run(lab: Lab) -> None:
    await lab.service.run("dw_ch")
    current = await lab.catalog.find_artifact(
        "dw_ch", "column_group", "silver.order_summary.total_amount"
    )
    assert current is not None
    await lab.catalog.save_artifact(
        ArtifactDraft(
            source_id="dw_ch",
            kind="column_group",
            subject=current.subject,
            payload=current.payload,
            status=ArtifactStatus.APPROVED,
            confidence=current.confidence,
            updated_by="steward",
        ),
        (await lab.catalog.artifact_history(current.artifact_id))[-1].evidence,
        NOW,
    )
    await lab.service.run("dw_ch", force=True)
    assert (await lab.groups())["silver.order_summary.total_amount"] == (
        "money",
        ArtifactStatus.APPROVED,
        2,
    )


def _returns(values: tuple[str, ...]) -> FakeTable:
    return FakeTable(
        namespace="silver",
        name="sz_returns",
        columns=(("return_id", "String"), ("percent_delivered", "String"), ("pincode", "String")),
        rows=tuple((f"R{i}", v, f"5600{i:02d}") for i, v in enumerate(values)),
        primary_key=("return_id",),
    )


async def test_numbers_stored_as_text_go_to_review(lab: Lab) -> None:
    lab.tables.append(_returns(("92.5", "88", "100", "75.25")))
    summary = await lab.service.run("dw_ch")
    (flag,) = await lab.catalog.list_artifacts("dw_ch", kind="numeric_text")
    assert flag.subject == "silver.sz_returns.percent_delivered"  # not the pincode: codes stay text
    assert flag.status is ArtifactStatus.REVIEW
    assert flag.payload["suggested_type"] == "decimal"
    assert flag.payload["native_type"] == "String"
    assert summary.run.stats["numeric_text"] == 1
    (revision,) = await lab.catalog.artifact_history(flag.artifact_id)
    assert revision.reason.startswith("String column whose sampled values are all numbers")
    assert [e.kind for e in revision.evidence] == ["numeric_values"]
    groups = await lab.groups()
    assert groups["silver.sz_returns.percent_delivered"][0] == "measure"  # and still grouped

    await lab.catalog.save_artifact(  # a steward confirms the type is wrong
        ArtifactDraft(
            source_id="dw_ch",
            kind="numeric_text",
            subject=flag.subject,
            payload=flag.payload,
            status=ArtifactStatus.APPROVED,
            confidence=flag.confidence,
            updated_by="user:steward",
        ),
        revision.evidence,
        NOW,
    )
    await lab.service.run("dw_ch", force=True)
    (kept,) = await lab.catalog.list_artifacts("dw_ch", kind="numeric_text")
    assert (kept.status, kept.version) == (ArtifactStatus.APPROVED, 2)  # the decision stands

    lab.replace(_returns(("92.5", "n/a", "100")))  # now it holds words too
    # only the data changed, not the definition: values are re-read on a forced run
    await lab.service.run("dw_ch", force=True)
    (gone,) = await lab.catalog.list_artifacts("dw_ch", kind="numeric_text")
    assert gone.status is ArtifactStatus.HIDDEN
    history = await lab.catalog.artifact_history(gone.artifact_id)
    assert history[-1].reason == "its values are no longer all numbers"


def _orders(name: str, columns: tuple[str, ...]) -> FakeTable:
    types = ("String", "UInt8", "String", "DateTime", "String", "Int32")
    return FakeTable(
        namespace="silver",
        name=name,
        columns=tuple(zip(columns, types, strict=True)),
        rows=tuple(
            (f"FC{i % 3}", i % 2, ("HD", "PUP")[i % 2], "2026-12-01 10:00:00", f"V{i}", i)
            for i in range(1, 9)
        ),
    )


async def test_glued_names_get_the_groups_of_their_snake_case_twins(lab: Lab) -> None:
    snake = ("fc_code", "is_active", "order_type", "created_time", "vehicle_id", "return_qty")
    glued = ("fccode", "isactive", "ordertype", "createdtime", "vehicleid", "returnqty")
    lab.tables += [_orders("sz_orders", snake), _orders("sz_ordersraw", glued)]
    await lab.service.run("dw_ch")
    groups = await lab.groups()
    twins = {g: groups[f"silver.sz_ordersraw.{g}"][0] for g in glued}
    assert twins == {
        s_name.replace("_", ""): groups[f"silver.sz_orders.{s_name}"][0] for s_name in snake
    }
    assert twins == {
        "fccode": "id",
        "isactive": "status",
        "ordertype": "attribute",
        "createdtime": "audit",
        "vehicleid": "id",
        "returnqty": "measure",
    }


async def test_the_glossary_groups_the_organisations_own_words() -> None:
    glossary = load_glossary(REPO / "semantic" / "column_glossary.yaml")
    products = FakeTable(
        namespace="silver",
        name="sz_productsraw",
        columns=(
            ("formfactor", "String"),
            ("fc_night_window", "String"),
            ("crate_capacity", "String"),
        ),
        rows=tuple((("pouch", "jar")[i % 2], "22:00-06:00", f"{10 + i} crates") for i in range(6)),
    )
    catalog = InMemoryCatalogStore()
    clock = FakeClock(NOW)
    await catalog.upsert_source(
        CatalogSource(
            source_id="dw_ch", engine="memory", display_name="W", created_at=NOW, updated_at=NOW
        )
    )
    service = IngestionService(
        {"dw_ch": source_settings()},
        catalog,
        lambda sid, _: InMemorySourceAdapter(sid, [products], clock=clock),
        clock,
        stages=[
            ProfileStage(100),
            ColumnGroupStage(status_max_distinct=50, min_confidence=0.5, glossary=glossary),
        ],
        stale_after_s=60,
    )
    await service.run("dw_ch")
    groups = {
        a.subject.rsplit(".", 1)[1]: a
        for a in await catalog.list_artifacts("dw_ch", kind="column_group")
    }
    assert {name: a.payload["group"] for name, a in groups.items()} == {
        "formfactor": "attribute",  # glued, split on the glossary's own words
        "fc_night_window": "attribute",
        "crate_capacity": "measure",  # text that isn't numbers: the steward says it's a measure
    }
    (revision,) = await catalog.artifact_history(groups["formfactor"].artifact_id)
    detail = next(e.details["detail"] for e in revision.evidence if e.kind == "glossary")
    assert str(detail).startswith("glossary: form_factor — The physical format")
