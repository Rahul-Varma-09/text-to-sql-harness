"""P2.2: table-driven tier boundaries, and tiering inside ingestion runs: decisions stick,
tiers don't churn, stale artifacts stay out, and people's decisions are left alone."""

from datetime import UTC, datetime, timedelta

import pytest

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
    IngestionService,
    ProfileStage,
    ScoringStage,
    TierPolicy,
    is_stale,
)
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)
POLICY = TierPolicy(conf_high=0.9, conf_low=0.6, impact_cut=50)
A, P, R, H = (
    ArtifactStatus.AUTO_ACCEPTED,
    ArtifactStatus.PROVISIONAL,
    ArtifactStatus.REVIEW,
    ArtifactStatus.HIDDEN,
)


@pytest.mark.parametrize(
    ("confidence", "impact", "tier"),
    [
        # confidence bands, low impact
        (0.99, 1, A), (0.9, 1, A), (0.8999, 1, P), (0.6, 1, P), (0.5999, 1, H), (0.0, 1, H),
        # the impact cut: at or above it, a person looks, whatever the confidence
        (0.99, 49.99, A), (0.99, 50, R), (0.75, 50, R), (0.1, 50, R), (0.99, 127, R),
        # missing scores
        (None, 1, R),   # no evidence to score: a person decides
        (0.95, None, A),  # no join graph yet: impact unknown, not high
    ],
)  # fmt: skip
def test_tier_boundaries(
    confidence: float | None, impact: float | None, tier: ArtifactStatus
) -> None:
    assert POLICY.tier(confidence, impact) is tier


@pytest.mark.parametrize(
    ("confidence", "impact", "reason"),
    [
        (0.95, 3, "tier: auto_accepted (confidence 0.95 >= 0.9, impact 3 < 50)"),
        (0.8, 1, "tier: provisional (confidence 0.8 in [0.6, 0.9), impact 1 < 50)"),
        (0.5, 1, "tier: hidden (confidence 0.5 < 0.6, impact 1 < 50)"),
        (0.98, 92, "tier: review (impact 92 >= 50)"),
        (None, 1, "tier: review (no evidence to score)"),
    ],
)
def test_every_tier_says_why(confidence: float | None, impact: float, reason: str) -> None:
    assert POLICY.explain(POLICY.tier(confidence, impact), confidence, impact) == reason


def test_equal_bands_leave_no_provisional_tier() -> None:
    strict = TierPolicy(conf_high=0.8, conf_low=0.8, impact_cut=10)
    assert [strict.tier(c, 1) for c in (0.8, 0.7999)] == [A, H]


# ------------------------------------------------------------------ inside ingestion

ROWS = tuple((i, f'["r{i}"]', 10.5 * i) for i in range(1, 81))
TABLE = FakeTable(
    namespace="silver",
    name="sz_tasks",
    # task_id: an id (high confidence); amount: money; ref_id: named like an id but an array
    # type, so too weak to trust (0.55)
    columns=(("task_id", "Int64"), ("ref_id", "Array"), ("amount", "Decimal(12, 2)")),
    rows=ROWS,
    primary_key=("task_id",),
)


class Lab:
    def __init__(self) -> None:
        self.table = TABLE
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
            source_stages=[ScoringStage(ConfidenceModel.default(min_overlap=0.9), POLICY)],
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

    async def tiers(self) -> dict[str, tuple[ArtifactStatus, int, bool]]:
        return {
            a.subject.rsplit(".", 1)[1]: (a.status, a.version, is_stale(a))
            for a in await self.catalog.list_artifacts("dw_ch", kind="column_group")
        }


@pytest.fixture
async def lab() -> Lab:
    return await Lab().start()


async def test_runs_put_every_artifact_in_its_tier(lab: Lab) -> None:
    stats = await lab.run()
    assert await lab.tiers() == {
        "task_id": (A, 2, False),  # proposed by the rules (v1), tiered by scoring (v2)
        "amount": (A, 2, False),
        "ref_id": (H, 2, False),  # kept, not used: 0.55 < 0.6
    }
    assert (stats["tier_auto_accepted"], stats["tier_hidden"]) == (2, 1)
    state = await lab.catalog.find_artifact("dw_ch", "column_group", "silver.sz_tasks.ref_id")
    assert state is not None
    history = await lab.catalog.artifact_history(state.artifact_id)
    assert history[-1].reason == "tier: hidden (confidence 0.55 < 0.6, impact 1 < 50)"
    assert state.updated_by == "rules:column_groups"  # tiering never claims authorship


async def test_tiers_do_not_churn(lab: Lab) -> None:
    await lab.run()
    before = await lab.tiers()
    stats = await lab.run(force=True)  # the stages re-propose everything: same conclusions
    assert "rescored" not in stats
    assert await lab.tiers() == before  # the low-confidence group stays hidden, no new version


async def test_stale_artifacts_stay_out_of_tiering_and_come_back_fresh(lab: Lab) -> None:
    await lab.run()
    lab.table = FakeTable(
        namespace="silver",
        name="sz_tasks",
        columns=(("task_id", "Int64"), ("amount", "Decimal(12, 2)")),
        rows=tuple((i, a) for i, _, a in ROWS),
        primary_key=("task_id",),
    )
    await lab.run()
    assert (await lab.tiers())["ref_id"] == (H, 3, True)  # stale: flagged, not re-tiered
    stats = await lab.run(force=True)
    assert (await lab.tiers())["ref_id"] == (H, 3, True)
    assert stats.get("tier_hidden", 0) == 0  # stale artifacts are not counted in any tier

    lab.table = TABLE  # the column is back
    await lab.run()
    assert (await lab.tiers())["ref_id"] == (H, 5, False)  # re-proposed (v4), tiered (v5)


async def test_a_persons_decision_is_never_re_tiered(lab: Lab) -> None:
    await lab.run()
    state = await lab.catalog.find_artifact("dw_ch", "column_group", "silver.sz_tasks.ref_id")
    assert state is not None
    await lab.catalog.save_artifact(
        ArtifactDraft(
            source_id="dw_ch",
            kind="column_group",
            subject=state.subject,
            payload=state.payload,
            status=ArtifactStatus.APPROVED,  # a steward confirms it is a reference id
            confidence=state.confidence,
            impact=state.impact,
            updated_by="steward",
        ),
        (await lab.catalog.artifact_history(state.artifact_id))[-1].evidence,
        NOW,
    )
    await lab.run(force=True)
    assert (await lab.tiers())["ref_id"] == (ArtifactStatus.APPROVED, 3, False)


async def test_llm_proposals_hidden_under_an_old_score_come_back(lab: Lab) -> None:
    """Descriptions written when LLM evidence was stored at 0.5 were hidden (0.5 < 0.6); with
    the model owning that score, the next run makes them provisional, without new LLM calls."""
    await lab.run()
    subject = "silver.sz_tasks.amount"
    old = EvidenceItem(kind="llm", score=0.5, details={}, observed_at=NOW)
    await lab.catalog.save_artifact(
        ArtifactDraft(
            source_id="dw_ch",
            kind="description",
            subject=subject,
            payload={"object": "silver.sz_tasks", "column": "amount", "text": "Task amount."},
            status=H,
            confidence=0.5,
            updated_by="llm:enrichment",
            reason="tier: hidden (confidence 0.5 < 0.6, impact 1 < 50)",
        ),
        [old],
        NOW,
    )
    await lab.run()
    found = await lab.catalog.find_artifact("dw_ch", "description", subject)
    assert found is not None
    assert (found.status, found.confidence, found.updated_by) == (P, 0.7, "llm:enrichment")
    latest = (await lab.catalog.artifact_history(found.artifact_id))[-1]
    assert latest.reason.startswith("tier: provisional (confidence 0.7")
