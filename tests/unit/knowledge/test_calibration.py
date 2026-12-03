"""P2.4: the spot-check sampling rate, the recalibration maths, and the loop between them: a
spot check is decided by a person and counted in the next recalibration report."""

from datetime import UTC, datetime, timedelta

import pytest

from harness.core import (
    ArtifactStatus,
    CatalogSource,
    FakeClock,
    FakeTable,
    InMemoryCatalogStore,
    InMemorySourceAdapter,
)
from harness.knowledge import (
    SPOT_CHECK,
    Calibrator,
    ColumnGroupStage,
    ConfidenceModel,
    Decision,
    DecisionItem,
    IngestionService,
    Label,
    ProfileStage,
    ReviewQueue,
    ScoringStage,
    TierPolicy,
    recommend_high,
    recommend_low,
    wilson,
)
from testkit.sources import source_settings

NOW = datetime(2026, 12, 1, tzinfo=UTC)

# ------------------------------------------------------------------ sampling


def test_the_spot_check_rate_is_the_share_sampled() -> None:
    policy = TierPolicy(conf_high=0.9, conf_low=0.6, impact_cut=50, spotcheck_rate=0.05)
    n = 20_000
    share = sum(policy.sampled(f"a-{i}", {"group": "id"}) for i in range(n)) / n
    assert 0.045 <= share <= 0.055  # 5% within about 3.2 standard deviations


def test_sampling_is_stable_and_redraws_when_content_changes() -> None:
    policy = TierPolicy(conf_high=0.9, conf_low=0.6, impact_cut=50, spotcheck_rate=0.5)
    draws = [policy.sampled(f"a-{i}", {"group": "id"}) for i in range(200)]
    assert draws == [policy.sampled(f"a-{i}", {"group": "id"}) for i in range(200)]  # stable
    redrawn = [policy.sampled(f"a-{i}", {"group": "money"}) for i in range(200)]
    assert redrawn != draws  # new content, new draw
    assert 60 <= sum(draws) <= 140
    never = TierPolicy(conf_high=0.9, conf_low=0.6, impact_cut=50, spotcheck_rate=0.0)
    always = TierPolicy(conf_high=0.9, conf_low=0.6, impact_cut=50, spotcheck_rate=1.0)
    assert not any(never.sampled(f"a-{i}", {}) for i in range(100))
    assert all(always.sampled(f"a-{i}", {}) for i in range(100))


# ------------------------------------------------------------------ the maths


@pytest.mark.parametrize(
    ("agreed", "total", "low", "high"),
    [(0, 0, 0.0, 1.0), (10, 10, 0.7225, 1.0), (95, 100, 0.8882, 0.9785), (50, 100, 0.4038, 0.5962)],
)
def test_wilson_interval(agreed: int, total: int, low: float, high: float) -> None:
    assert tuple(round(b, 4) for b in wilson(agreed, total)) == (low, high)


def _labels(confidence: float, agreed: int, rejected: int) -> list[Label]:
    return [Label(confidence, True)] * agreed + [Label(confidence, False)] * rejected


def test_conf_high_is_the_lowest_level_people_reliably_agree_with() -> None:
    labels = _labels(0.95, 100, 0) + _labels(0.85, 34, 6)
    advice = recommend_high(labels, current=0.9, target=0.95, min_samples=30)
    # from 0.85 up, 134 of 140 agreed (lower bound 0.909 < 0.95); from 0.95 up, 100 of 100
    assert (advice.recommended, advice.changed, advice.samples) == (0.95, True, 100)
    assert advice.bound == round(wilson(100, 100)[0], 4)
    assert advice.why.startswith("people agreed with 100 of 100 decisions at confidence >= 0.95")


def test_conf_high_can_come_down_when_people_agree_lower() -> None:
    advice = recommend_high(_labels(0.8, 200, 0), current=0.9, target=0.95, min_samples=30)
    assert (advice.recommended, advice.changed, advice.agreement) == (0.8, True, 1.0)


@pytest.mark.parametrize(
    ("labels", "why"),
    [
        (_labels(0.95, 10, 0), "keep: only 10 decisions; at least 30 are needed"),
        (
            _labels(0.95, 50, 50),
            "keep: no confidence level reaches 0.95 agreement with 30+ decisions",
        ),
    ],
)
def test_conf_high_is_kept_without_enough_evidence(labels: list[Label], why: str) -> None:
    advice = recommend_high(labels, current=0.9, target=0.95, min_samples=30)
    assert (advice.recommended, advice.changed, advice.why) == (0.9, False, why)


def test_conf_low_is_the_highest_level_below_which_people_mostly_reject() -> None:
    labels = _labels(0.5, 8, 32) + _labels(0.7, 60, 0)
    advice = recommend_low(labels, current=0.6, ceiling=0.5, below_high=0.9, min_samples=30)
    # below 0.7: 8 of 40 agreed (upper bound 0.35 <= 0.5); 0.7 itself is all approvals
    assert (advice.recommended, advice.changed, advice.samples, advice.agreement) == (
        0.7,
        True,
        40,
        0.2,
    )
    capped = recommend_low(labels, current=0.6, ceiling=0.5, below_high=0.65, min_samples=30)
    assert capped.recommended == 0.6  # never above CONF_HIGH: falls back to a lower level
    kept = recommend_low(
        _labels(0.5, 30, 10), current=0.6, ceiling=0.5, below_high=0.9, min_samples=30
    )
    assert (kept.recommended, kept.changed) == (0.6, False)


# ------------------------------------------------------------------ the loop


TABLE = FakeTable(
    namespace="silver",
    name="sz_tasks",
    columns=(("task_id", "Int64"), ("amount", "Decimal(12, 2)")),
    rows=tuple((i, 10.5 * i) for i in range(1, 41)),
    primary_key=("task_id",),
)


async def test_spot_checks_are_reviewed_and_counted() -> None:
    catalog = InMemoryCatalogStore()
    clock = FakeClock(NOW)
    await catalog.upsert_source(
        CatalogSource(
            source_id="dw_ch", engine="memory", display_name="W", created_at=NOW, updated_at=NOW
        )
    )
    policy = TierPolicy(conf_high=0.9, conf_low=0.6, impact_cut=50, spotcheck_rate=1.0)
    service = IngestionService(
        {"dw_ch": source_settings()},
        catalog,
        lambda sid, _: InMemorySourceAdapter(sid, [TABLE], clock=clock),
        clock,
        stages=[ProfileStage(100), ColumnGroupStage(status_max_distinct=50, min_confidence=0.5)],
        source_stages=[ScoringStage(ConfidenceModel.default(min_overlap=0.9), policy)],
        stale_after_s=60,
    )
    stats = (await service.run("dw_ch")).run.stats
    assert stats["spot_checks"] == 2  # both would-be auto-accepts, at rate 1.0
    queue = ReviewQueue(catalog, clock)
    page = await queue.page()
    assert {i.reason for i in page.items} == {
        f"{SPOT_CHECK}auto_accepted (confidence 0.95 >= 0.9, impact 1 < 50), sampled at 1"
    }
    clock.advance(timedelta(minutes=1))
    assert "rescored" not in (await service.run("dw_ch", force=True)).run.stats  # stable

    amount, task = sorted(page.items, key=lambda i: i.subject)
    await queue.decide(
        [DecisionItem(artifact_id=amount.artifact_id, version=amount.version)],
        Decision.APPROVE,
        actor="user:s",
    )
    await queue.decide(
        [DecisionItem(artifact_id=task.artifact_id, version=task.version)],
        Decision.REJECT,
        actor="user:s",
    )

    calibrator = Calibrator(
        catalog,
        clock,
        conf_high=0.9,
        conf_low=0.6,
        target_precision=0.95,
        hide_precision=0.5,
        min_samples=30,
    )
    report = await calibrator.record("dw_ch")
    assert (report.decisions, report.spot_checks, report.spot_check_agreement) == (2, 2, 0.5)
    assert (report.conf_high.changed, report.conf_low.changed) == (False, False)  # too few
    stored = await catalog.find_artifact("dw_ch", "calibration", "tier-thresholds")
    assert stored is not None
    assert stored.payload["spot_checks"] == 2
    clock.advance(timedelta(minutes=1))
    await service.run("dw_ch", force=True)
    after = await catalog.find_artifact("dw_ch", "calibration", "tier-thresholds")
    assert after is not None
    assert (after.status, after.version) == (ArtifactStatus.PROPOSED, 1)  # never scored or tiered
    assert (await queue.page()).total == 0
