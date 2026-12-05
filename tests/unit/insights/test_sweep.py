"""The insights sweep (P7.10) with scripted detectors: detect, re-validate what is new, judge
it; a failing stage doesn't stop the others; each sweep audited."""

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from harness.core import (
    CoreModel,
    Evidence,
    FakeClock,
    Filter,
    FilterOp,
    Finding,
    FindingCategory,
    FindingKind,
    FindingQuery,
    Impact,
    InMemoryAuditLog,
    InMemoryEventStore,
    InMemoryFindingStore,
    Measure,
    MeasureKind,
    Principal,
    PrincipalKind,
    QueryFailedError,
    QueryIR,
    QueryResult,
    ResultColumn,
    Role,
    SemanticModel,
)
from harness.insights import (
    EvidenceValidator,
    GrowthError,
    InsightsService,
    Laya,
    LayaThresholds,
    RuleRows,
    Sweep,
    Thresholds,
    load_laya,
)
from testkit.contracts.findings import HALF_LIFE_H, NOW

REPO = Path(__file__).resolve().parents[3]
ALL = FindingQuery(limit=100)
TRUTH = {"Pune": 1000.0, "Delhi": 700.0, "Mumbai": 2500.0}


def finding(city: str, observed: float, *, money: float | None = None) -> Finding:
    return Finding(
        kind=FindingKind.ANOMALY,
        category=FindingCategory.MISTAKE,
        domain="sales",
        title=f"Revenue moved in {city}",
        summary="Moved.",
        metrics=("orders.revenue",),
        segment={"customers.city": city},
        evidence=(
            Evidence(
                ir=QueryIR(
                    metrics=("orders.revenue",),
                    filters=(Filter(member="customers.city", op=FilterOp.EQUALS, values=(city,)),),
                ),
                measure=Measure(kind=MeasureKind.VALUE, metric="orders.revenue"),
                observed=observed,
                sample_size=100,
                as_of=NOW,
                result_hash="h",
            ),
        ),
        impact=Impact(amount=Decimal(str(money)), currency="INR", basis="b") if money else None,
        confidence=0.9,
        detector="anomaly",
        detector_version="v1",
        detected_at=NOW,
    )


PUNE = finding("Pune", 1000)  # true: approve
DELHI = finding("Delhi", 500)  # the warehouse says 700: rejected
MUMBAI = finding("Mumbai", 2500, money=900)  # true, but money: held


class Outcome(CoreModel):
    name: str
    found: int


class Detector:
    def __init__(self, service: InsightsService, findings: list[Finding], fail: bool = False):
        self.service, self.findings, self.fail = service, findings, fail

    async def run(self, model: SemanticModel) -> list[Outcome]:
        if self.fail:
            raise QueryFailedError("the source is down")
        for f in self.findings:
            await self.service.record(f)
        return [Outcome(name="scripted", found=len(self.findings))]


class Warehouse:
    def __init__(self) -> None:
        self.down = False

    async def run(self, ir: QueryIR) -> RuleRows:
        if self.down:
            raise QueryFailedError("the source is down")
        (city,) = ir.filters[0].values
        keys = ["orders.revenue"]
        return RuleRows(
            keys=keys,
            result=QueryResult(
                columns=(ResultColumn(name=keys[0], native_type="x"),),
                rows=((TRUTH[str(city)],),),
                truncated=False,
                elapsed_ms=1,
            ),
        )


class Rig:
    def __init__(self) -> None:
        self.clock = FakeClock(NOW)
        self.audit = InMemoryAuditLog()
        self.service = InsightsService(
            InMemoryFindingStore(), self.audit, self.clock, currency="INR", half_life_h=HALF_LIFE_H
        )
        self.warehouse = Warehouse()
        validator = EvidenceValidator(self.warehouse, self.service, self.clock, tolerance=0.001)
        thresholds = LayaThresholds(
            Thresholds(min_sample=30, max_freshness_h=24, min_confidence=0.6),
            InMemoryEventStore(),
            self.audit,
            self.clock,
        )
        laya = Laya(load_laya(REPO / "laya" / "rules"), thresholds, self.service, self.clock)
        self.validator, self.laya = validator, laya

    def sweep(self, *stages: tuple[str, Any]) -> Sweep:
        return Sweep(stages, self.validator, self.laya, self.service, self.audit, self.clock)

    async def model(self) -> SemanticModel:
        return SemanticModel()


async def test_detect_then_validate_then_judge() -> None:
    rig = Rig()
    detector = Detector(rig.service, [PUNE, DELHI, MUMBAI])
    report = await rig.sweep(("anomaly", lambda: detector)).run(rig.model)
    assert report.ok
    assert report.findings == 3
    assert report.validated == {"verified": 2, "mismatch": 1}
    assert report.verdicts == {"approve": 1, "reject": 1, "hold": 1}
    (stage,) = report.detectors
    assert (stage.name, stage.status, stage.outcomes) == (
        "anomaly",
        "ok",
        ({"name": "scripted", "found": 3},),
    )
    stored = {f.title: f for f in (await rig.service.inbox(ALL)).items}
    delhi = stored["Revenue moved in Delhi"]
    assert delhi.validation is not None
    assert delhi.validation.status == "mismatch"
    assert delhi.verdict is not None
    assert delhi.verdict.rule_ids == ("evidence-does-not-reproduce",)
    assert stored["Revenue moved in Mumbai"].verdict.rule_ids[0] == "laya:money"  # type: ignore[union-attr]
    (entry,) = await rig.audit.entries(action_prefix="insights.sweep.completed")
    assert (entry.actor, entry.subject) == ("service:insights-sweep", report.sweep_id)
    assert entry.details["verdicts"] == {"approve": 1, "reject": 1, "hold": 1}


async def test_only_what_is_new_since_the_last_check_is_rechecked() -> None:
    rig = Rig()
    await rig.sweep(("anomaly", lambda: Detector(rig.service, [PUNE, DELHI]))).run(rig.model)
    rig.clock.advance(timedelta(days=1))
    again = await rig.sweep(("anomaly", lambda: Detector(rig.service, [PUNE]))).run(rig.model)
    assert again.validated == {"verified": 1}  # Pune found again: new evidence, checked again
    assert again.verdicts == {"approve": 1}
    assert again.findings == 2  # Delhi is still open, its check still stands
    pune = next(f for f in (await rig.service.inbox(ALL)).items if "Pune" in f.title)
    assert (pune.times_seen, pune.validation.checked_at) == (2, rig.clock.now())  # type: ignore[union-attr]


async def test_closed_findings_are_left_alone() -> None:
    rig = Rig()
    stored = await rig.service.record(DELHI)
    who = Principal(
        subject_id="u-ravi",
        kind=PrincipalKind.USER,
        display_name="Ravi",
        roles=frozenset({Role.ANALYST}),
    )
    await rig.service.dismiss(stored.id, who, "known")
    report = await rig.sweep().run(rig.model)
    assert (report.findings, report.validated, report.verdicts) == (0, {}, {})


async def test_a_failing_stage_doesnt_stop_the_others() -> None:
    rig = Rig()

    def broken() -> Any:
        raise GrowthError("growth.yaml is malformed")

    report = await rig.sweep(
        ("invariant_rules", lambda: Detector(rig.service, [], fail=True)),
        ("growth", broken),
        ("anomaly", lambda: Detector(rig.service, [PUNE])),
    ).run(rig.model)
    assert [(s.name, s.status, s.message) for s in report.detectors] == [
        ("invariant_rules", "failed", "the source is down"),
        ("growth", "failed", "growth.yaml is malformed"),
        ("anomaly", "ok", ""),
    ]
    assert not report.ok
    assert report.verdicts == {"approve": 1}


async def test_a_source_down_while_checking_holds_the_finding() -> None:
    rig = Rig()
    rig.warehouse.down = True
    report = await rig.sweep(("anomaly", lambda: Detector(rig.service, [PUNE]))).run(rig.model)
    assert report.validated == {"failed": 1}
    assert report.verdicts == {"hold": 1}  # evidence not re-run: a person looks
    assert report.failures == ()
