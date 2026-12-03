"""P2.1: known evidence gives known confidence; the join graph gives known impact; the
scoring stage reproduces the stages' confidences, adds impact, and leaves decisions alone."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import JsonValue

from harness.core import (
    Artifact,
    ArtifactDraft,
    ArtifactStatus,
    CatalogSource,
    EvidenceItem,
    FakeClock,
    InMemoryCatalogStore,
    InMemorySourceAdapter,
)
from harness.knowledge import (
    CAP,
    ColumnGroupStage,
    Combine,
    ConfidenceModel,
    Gate,
    IngestionService,
    ProfileStage,
    RelationshipStage,
    ScoringStage,
    impacts,
)
from testkit.seed import fake_tables, relationships
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)
MODEL = ConfidenceModel.default(min_overlap=0.9)


def ev(kind: str, score: float) -> EvidenceItem:
    return EvidenceItem(kind=kind, score=score, details={}, observed_at=NOW)


# ------------------------------------------------------------------ confidence


@pytest.mark.parametrize(
    ("kind", "evidence", "expected"),
    [
        # column groups: rule signals add up (the name, the key, the type), capped below 1
        ("column_group", [ev("id_name", 0.55), ev("primary_key", 0.3), ev("id_type", 0.1)], 0.95),
        ("column_group", [ev("money_name", 0.55)], 0.55),
        (
            "column_group",
            [ev("audit_name", 0.7), ev("audit_type", 0.25), ev("time_name", 0.3)],
            CAP,
        ),
        # an LLM-proposed group counts at GROUP_CONFIDENCE, whatever score it was stored with
        ("column_group", [ev("llm", 0.5)], 0.7),
        ("column_group", [ev("llm", 0.7), ev("status_name", 0.5)], CAP),  # 1.2, capped
        # joins: independent evidence combines as noisy-OR; overlap confirms or demotes
        ("relationship", [ev("name_match", 0.6), ev("value_overlap", 1.0)], 0.8),
        ("relationship", [ev("name_match", 0.6), ev("value_overlap", 0.95)], 0.79),
        ("relationship", [ev("name_match", 0.6), ev("value_overlap", 0.5)], 0.3),  # demoted
        ("relationship", [ev("name_match", 0.6), ev("value_overlap", 0.0)], 0.0),  # disjoint
        ("relationship", [ev("declared_fk", 0.95), ev("value_overlap", 1.0)], 0.975),
        (
            "relationship",
            [ev("name_match", 0.6), ev("query_log_join", 0.75), ev("value_overlap", 1.0)],
            0.95,  # 1 - 0.4 * 0.25 = 0.9, then the overlap: 1 - 0.1 * 0.5
        ),
        (
            "relationship",
            [ev("declared_fk", 0.95), ev("name_match", 0.6), ev("query_log_join", 0.9)],
            CAP,  # 0.998: only a person makes a join certain
        ),
        ("relationship", [ev("value_overlap", 1.0)], 0.5),  # overlap alone is weak support
        # descriptions: what the LLM wrote, at its score
        ("description", [ev("llm", 0.5)], 0.7),  # at DESCRIPTION_CONFIDENCE
    ],
)
def test_known_evidence_gives_known_confidence(
    kind: str, evidence: list[EvidenceItem], expected: float
) -> None:
    assert MODEL.confidence(kind, evidence) == expected


def test_no_evidence_means_no_opinion() -> None:
    assert MODEL.confidence("relationship", []) is None


def test_the_model_sets_scores_that_are_settings_not_measurements() -> None:
    """LLM evidence written when the setting was 0.5 counts at today's setting (P2.2 raised it
    to 0.7); only for the kinds it's assigned to, and measured evidence keeps its own score."""
    stored = [ev("llm", 0.5)]
    assert MODEL.confidence("description", stored) == MODEL.confidence(
        "description", [ev("llm", 0.7)]
    )
    custom = ConfidenceModel(
        combine={"description": Combine.NOISY_OR}, assigned={("description", "llm"): 0.65}
    )
    assert custom.confidence("description", stored) == 0.65
    assert custom.confidence("relationship", stored) == 0.5  # not assigned for joins
    assert MODEL.confidence("relationship", [ev("name_match", 0.6)]) == 0.6


def test_weights_scale_trust_in_an_evidence_kind() -> None:
    sceptical = ConfidenceModel(combine={"description": Combine.NOISY_OR}, weights={"llm": 0.6})
    assert sceptical.confidence("description", [ev("llm", 0.5)]) == 0.3
    gated = ConfidenceModel(combine={}, gates={"probe": Gate(below=0.5, weight=0.0)})
    assert gated.confidence("x", [ev("hint", 0.8), ev("probe", 0.25)]) == 0.2
    assert gated.confidence("x", [ev("hint", 0.8), ev("probe", 0.75)]) == 0.8


# ------------------------------------------------------------------ impact


def _artifact(
    kind: str,
    subject: str,
    payload: dict[str, JsonValue],
    status: ArtifactStatus = ArtifactStatus.PROPOSED,
) -> Artifact:
    return Artifact(
        artifact_id=f"a-{subject}",
        source_id="dw_ch",
        kind=kind,
        subject=subject,
        payload=payload,
        status=status,
        confidence=0.8,
        impact=None,
        version=1,
        content_hash="h",
        created_at=NOW,
        updated_at=NOW,
        updated_by="rules",
    )


def _join(child: str, parent: str, status: ArtifactStatus = ArtifactStatus.PROPOSED) -> Artifact:
    (c_obj, c_col), (p_obj, p_col) = child.rsplit(".", 1), parent.rsplit(".", 1)
    return _artifact(
        "relationship",
        f"{child}->{parent}",
        {"from": {"object": c_obj, "column": c_col}, "to": {"object": p_obj, "column": p_col}},
        status,
    )


def _column(kind: str, obj: str, column: str | None) -> Artifact:
    subject = f"{obj}.{column}" if column else obj
    payload: dict[str, JsonValue] = {"object": obj}
    if column:
        payload["column"] = column
    return _artifact(kind, subject, payload)


def test_impact_from_the_join_graph() -> None:
    """A fulfilment-centre hub: three tables join to it; shipments join to trips."""
    artifacts = [
        _join("s.trip.fc_code", "s.fc.fc_code"),
        _join("s.vehicle.fc_code", "s.fc.fc_code"),
        _join("s.employee.fc_code", "s.fc.fc_code"),
        _join("s.shipment.trip_id", "s.trip.trip_id"),
        _join("s.ghost.fc_code", "s.fc.fc_code", ArtifactStatus.REJECTED),  # doesn't count
        _column("column_group", "s.fc", "fc_code"),  # the hub's key
        _column("column_group", "s.trip", "fc_code"),  # a join column on trips
        _column("column_group", "s.trip", "close_km"),  # a plain column
        _column("description", "s.fc", None),  # the hub itself
        _column("description", "s.shipment", None),  # a leaf
    ]
    computed = impacts(artifacts)
    found = {a.subject: computed.get(a.artifact_id) for a in artifacts}
    assert found == {
        # 3 joins share the hub key; shipments reach the hub through trips
        "s.trip.fc_code->s.fc.fc_code": 3 + 1,
        "s.vehicle.fc_code->s.fc.fc_code": 3 + 0,
        "s.employee.fc_code->s.fc.fc_code": 3 + 0,
        "s.shipment.trip_id->s.trip.trip_id": 1 + 0,
        "s.ghost.fc_code->s.fc.fc_code": None,
        "s.fc.fc_code": 1 + 3 + 4,  # its joins + trip, vehicle, employee, shipment upstream
        "s.trip.fc_code": 1 + 0 + 1,  # a join column; shipments are upstream of trips
        "s.trip.close_km": 1,
        "s.fc": 1 + 4,
        "s.shipment": 1,
    }


# ------------------------------------------------------------------ the stage


SUBSET = (
    "silver.sz_fc_master",
    "silver.sz_trip",
    "silver.sz_vehicle",
    "silver.sz_driver",
    "silver.sz_employee",
)
SEED = fake_tables(SUBSET)  # built once, outside the per-test timeout


class Lab:
    def __init__(self) -> None:
        self.catalog = InMemoryCatalogStore()
        self.clock = FakeClock(NOW)
        self.service = IngestionService(
            {"dw_ch": source_settings()},
            self.catalog,
            lambda sid, _: InMemorySourceAdapter(sid, SEED, clock=self.clock),
            self.clock,
            stages=[
                ProfileStage(1000),
                ColumnGroupStage(status_max_distinct=50, min_confidence=0.5),
            ],
            source_stages=[
                RelationshipStage(
                    overlap_sample_rows=1000,
                    min_overlap=0.9,
                    min_confidence=0.5,
                    query_log_lookback=timedelta(days=30),
                    query_log_limit=10,
                ),
                ScoringStage(MODEL),
            ],
            stale_after_s=60,
        )

    async def start(self) -> Lab:
        await self.catalog.upsert_source(
            CatalogSource(
                source_id="dw_ch", engine="memory", display_name="W", created_at=NOW, updated_at=NOW
            )
        )
        return self

    async def run(self, *, force: bool = False) -> dict[str, object]:
        self.clock.advance(timedelta(minutes=1))
        return dict((await self.service.run("dw_ch", force=force)).run.stats)


@pytest.fixture
async def lab() -> Lab:
    return await Lab().start()


async def test_scoring_adds_impact_and_agrees_with_the_stages(lab: Lab) -> None:
    stats = await lab.run()
    artifacts = await lab.catalog.list_artifacts("dw_ch")
    assert stats["rescored"] == len(artifacts)  # every artifact gets its impact
    for artifact in artifacts:
        history = await lab.catalog.artifact_history(artifact.artifact_id)
        assert [h.version for h in history] == [1, 2]
        assert history[1].confidence == history[0].confidence  # the stages already agree
        assert history[1].impact is not None
        assert history[1].reason.startswith("scored:")
        assert artifact.updated_by == history[0].changed_by  # authorship unchanged
    joins = {a.subject: a for a in artifacts if a.kind == "relationship"}
    truth = {r.subject for r in relationships() if r.table in SUBSET and r.ref_table in SUBSET}
    assert set(joins) == truth
    hub = joins["silver.sz_trip.fc_code->silver.sz_fc_master.fc_code"]
    leaf = joins["silver.sz_trip.vehicle_id->silver.sz_vehicle.vehicle_id"]
    assert (hub.impact or 0) > (leaf.impact or 0)


async def test_unchanged_evidence_means_no_new_versions(lab: Lab) -> None:
    await lab.run()
    assert "rescored" not in await lab.run(force=True)


async def test_a_persons_decision_is_left_alone(lab: Lab) -> None:
    await lab.run()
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
            impact=None,
            updated_by="steward",
        ),
        (await lab.catalog.artifact_history(current.artifact_id))[-1].evidence,
        NOW,
    )
    await lab.run(force=True)
    approved = await lab.catalog.find_artifact("dw_ch", "relationship", subject)
    assert approved is not None
    assert (approved.status, approved.impact, approved.updated_by) == (
        ArtifactStatus.APPROVED,
        None,
        "steward",
    )
