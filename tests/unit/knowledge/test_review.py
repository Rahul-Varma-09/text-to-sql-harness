"""P2.3: the review queue's ranking order, the effects of bulk decisions, and the diff a
re-review shows after a decided artifact changes."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import JsonValue

from harness.core import (
    ArtifactDraft,
    ArtifactStatus,
    CatalogSource,
    EvidenceItem,
    FakeClock,
    FakeTable,
    InMemoryCatalogStore,
    InMemorySourceAdapter,
)
from harness.knowledge import (
    ColumnGroupStage,
    ConfidenceModel,
    Decision,
    DecisionItem,
    IngestionService,
    ProfileStage,
    ReviewQueue,
    ScoringStage,
    TierPolicy,
)
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)
REVIEW = ArtifactStatus.REVIEW


async def _catalog(*sources: str) -> InMemoryCatalogStore:
    catalog = InMemoryCatalogStore()
    for source_id in sources:
        await catalog.upsert_source(
            CatalogSource(
                source_id=source_id,
                engine="memory",
                display_name=source_id,
                created_at=NOW,
                updated_at=NOW,
            )
        )
    return catalog


async def _save(
    catalog: InMemoryCatalogStore,
    subject: str,
    confidence: float | None,
    impact: float | None,
    *,
    source_id: str = "dw_ch",
    kind: str = "relationship",
    status: ArtifactStatus = REVIEW,
) -> str:
    payload: dict[str, JsonValue] = {"join": subject}
    saved = await catalog.save_artifact(
        ArtifactDraft(
            source_id=source_id,
            kind=kind,
            subject=subject,
            payload=payload,
            status=status,
            confidence=confidence,
            impact=impact,
            updated_by="rules:relationships",
            reason="tier: review",
        ),
        [EvidenceItem(kind="name_match", score=0.6, details={}, observed_at=NOW)],
        NOW,
    )
    return saved.artifact_id


# ------------------------------------------------------------------ ranking


async def test_highest_impact_times_uncertainty_first() -> None:
    catalog = await _catalog("dw_ch", "ops_ch")
    await _save(catalog, "hub join, confident", 0.98, 92)  # 92 x 0.02 = 1.84
    await _save(catalog, "hub join, doubtful", 0.8, 60)  # 60 x 0.2 = 12
    await _save(catalog, "key column", 0.95, 127, kind="column_group")  # 127 x 0.05 = 6.35
    await _save(catalog, "no evidence", None, None)  # 1 x 1 = 1
    await _save(catalog, "tie, wider", 0.5, 4)  # 4 x 0.5 = 2
    await _save(catalog, "tie, narrower", 0.0, 2)  # 2 x 1 = 2
    await _save(catalog, "other source", 0.7, 30, source_id="ops_ch")  # 30 x 0.3 = 9
    await _save(catalog, "accepted, not in review", 0.5, 99, status=ArtifactStatus.AUTO_ACCEPTED)
    queue = ReviewQueue(catalog, FakeClock(NOW))

    page = await queue.page()
    assert [(i.subject, i.priority) for i in page.items] == [
        ("hub join, doubtful", 12.0),
        ("other source", 9.0),
        ("key column", 6.35),
        ("tie, wider", 2.0),  # equal priority: the higher impact first
        ("tie, narrower", 2.0),
        ("hub join, confident", 1.84),
        ("no evidence", 1.0),
    ]
    assert page.total == 7
    second = await queue.page(limit=2, offset=2)
    assert [i.subject for i in second.items] == ["key column", "tie, wider"]
    assert second.total == 7
    only = await queue.page(source_id="dw_ch", kind="column_group")
    assert [i.subject for i in only.items] == ["key column"]
    item = page.items[0]
    assert (item.reason, [e.kind for e in item.evidence], item.diff) == (
        "tier: review",
        ["name_match"],
        None,
    )


# ------------------------------------------------------------------ bulk decisions


async def test_bulk_decisions_and_their_effects() -> None:
    catalog = await _catalog("dw_ch")
    a = await _save(catalog, "a", 0.8, 60)
    b = await _save(catalog, "b", 0.7, 55)
    changed = await _save(catalog, "changed", 0.8, 60)
    await catalog.save_artifact(  # a stage moved it on after the reviewer loaded the queue
        ArtifactDraft(
            source_id="dw_ch",
            kind="relationship",
            subject="changed",
            payload={"join": "changed, again"},
            status=REVIEW,
            confidence=0.8,
            impact=60,
            updated_by="rules:relationships",
        ),
        [],
        NOW,
    )
    queue = ReviewQueue(catalog, FakeClock(NOW + timedelta(hours=1)))
    results = await queue.decide(
        [
            DecisionItem(artifact_id=a, version=1),
            DecisionItem(artifact_id=b, version=1),
            DecisionItem(artifact_id=changed, version=1),
            DecisionItem(artifact_id="nope", version=1),
        ],
        Decision.APPROVE,
        actor="user:u-1",
        note="checked against the FC list",
    )
    assert [(r.outcome, r.status, r.version) for r in results] == [
        ("decided", ArtifactStatus.APPROVED, 2),
        ("decided", ArtifactStatus.APPROVED, 2),
        ("conflict", REVIEW, 2),  # they saw v1; v2 is different: not approved blindly
        ("not_found", None, None),
    ]
    approved = await catalog.get_artifact(a)
    assert approved is not None
    assert (approved.updated_by, approved.confidence, approved.impact) == ("user:u-1", 0.8, 60)
    history = await catalog.artifact_history(a)
    assert history[-1].reason == "checked against the FC list"
    assert [e.kind for e in history[-1].evidence] == ["name_match"]  # evidence kept

    assert [i.subject for i in (await queue.page()).items] == ["changed"]  # decided ones leave

    again = await queue.decide(
        [DecisionItem(artifact_id=a, version=2)], Decision.APPROVE, actor="user:u-2"
    )
    assert again[0].outcome == "unchanged"
    rejected = await queue.decide(
        [DecisionItem(artifact_id=a, version=2)], Decision.REJECT, actor="user:u-2"
    )
    assert (rejected[0].outcome, rejected[0].status) == ("decided", ArtifactStatus.REJECTED)
    assert (await catalog.artifact_history(a))[-1].reason == "rejected by a reviewer"


# ------------------------------------------------------------------ re-review as a diff

ROWS = tuple((i, 10.5 * i) for i in range(1, 41))


def _table(amount_type: str) -> FakeTable:
    return FakeTable(
        namespace="silver",
        name="sz_tasks",
        columns=(("task_id", "Int64"), ("amount", amount_type)),
        rows=ROWS,
        primary_key=("task_id",),
    )


class Lab:
    def __init__(self) -> None:
        self.table = _table("Decimal(12, 2)")
        self.catalog = InMemoryCatalogStore()
        self.clock = FakeClock(NOW)
        self.service = IngestionService(
            {"dw_ch": source_settings()},
            self.catalog,
            lambda sid, _: InMemorySourceAdapter(sid, [self.table], clock=self.clock),
            self.clock,
            stages=[
                ProfileStage(100),
                ColumnGroupStage(status_max_distinct=50, min_confidence=0.5),
            ],
            source_stages=[
                ScoringStage(
                    ConfidenceModel.default(min_overlap=0.9),
                    TierPolicy(conf_high=0.9, conf_low=0.6, impact_cut=50),
                )
            ],
            stale_after_s=60,
        )
        self.queue = ReviewQueue(self.catalog, self.clock)

    async def run(self, *, force: bool = False) -> None:
        self.clock.advance(timedelta(minutes=1))
        await self.service.run("dw_ch", force=force)

    async def amount(self) -> tuple[str, ArtifactStatus, int]:
        found = await self.catalog.find_artifact("dw_ch", "column_group", "silver.sz_tasks.amount")
        assert found is not None
        return found.artifact_id, found.status, found.version


@pytest.fixture
async def lab() -> Lab:
    lab = Lab()
    await lab.catalog.upsert_source(
        CatalogSource(
            source_id="dw_ch", engine="memory", display_name="W", created_at=NOW, updated_at=NOW
        )
    )
    return lab


async def test_a_decided_artifact_that_changes_comes_back_as_a_diff(lab: Lab) -> None:
    await lab.run()
    artifact_id, status, version = await lab.amount()
    assert status is ArtifactStatus.AUTO_ACCEPTED  # Decimal + amount name: 0.95, impact 1
    await lab.queue.decide(
        [DecisionItem(artifact_id=artifact_id, version=version)],
        Decision.APPROVE,
        actor="user:steward",
    )
    await lab.run(force=True)
    assert (await lab.amount())[1] is ArtifactStatus.APPROVED  # same conclusion: decision stands

    lab.table = _table("Float64")  # the type changes: still money, with weaker type evidence
    await lab.run()
    _, status, _ = await lab.amount()
    assert status is REVIEW  # back to a person, though 0.85 would otherwise be provisional
    page = await lab.queue.page()
    (item,) = page.items
    assert item.reason == f"re-review: changed since approved in v{version + 1}"
    assert item.diff is not None
    assert (item.diff.since_status, item.diff.since_version, item.diff.decided_by) == (
        ArtifactStatus.APPROVED,
        version + 1,
        "user:steward",
    )
    assert [(c.field, c.before, c.after) for c in item.diff.changes] == [
        ("native_type", "Decimal(12, 2)", "Float64"),
        ("type_family", "decimal", "float"),
        ("confidence", 0.95, 0.85),
    ]
    assert (item.diff.evidence_added, item.diff.evidence_removed) == ((), ())

    await lab.run(force=True)  # it waits for a person; tiering doesn't move it on
    assert (await lab.amount())[1] is REVIEW
    current = await lab.amount()
    await lab.queue.decide(
        [DecisionItem(artifact_id=current[0], version=current[2])],
        Decision.APPROVE,
        actor="user:steward",
    )
    await lab.run(force=True)
    assert (await lab.amount())[1] is ArtifactStatus.APPROVED
    assert (await lab.queue.page()).total == 0
