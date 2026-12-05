"""The insights sweep (P7.10): everything the insights module does on a schedule, in order.

1. **Detect**: the invariant rules (P7.2), the anomaly monitors (P7.3) and the growth
   detectors (P7.5), each recording what it finds (a finding found again is updated, and its
   old evidence check cleared).
2. **Re-validate** (P7.6) every open finding whose evidence hasn't been re-run since it was
   last found.
3. **Judge** (P7.7) each finding re-validated in this sweep, with its domain's thresholds.

A stage that fails (the model can't be loaded, the source is down) is reported and the
sweep goes on with the next: one broken detector never costs the others their run. Each
sweep is audited (``insights.sweep.completed``) with its report. Delivery stays a person's
call: the sweep never sends a digest or opens a ticket.
"""

from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import uuid4

from pydantic import JsonValue

from harness.core import (
    AuditEntry,
    AuditLog,
    Clock,
    CoreModel,
    Finding,
    FindingQuery,
    FindingStatus,
    HarnessError,
    SemanticModel,
)
from harness.insights.evidence import EvidenceValidator
from harness.insights.laya import Laya
from harness.insights.service import InsightsService

OPEN = frozenset({FindingStatus.NEW, FindingStatus.ACCEPTED})
PAGE = 200
ACTOR = "service:insights-sweep"


class Detector(Protocol):
    async def run(self, model: SemanticModel) -> Sequence[CoreModel]: ...


class StageReport(CoreModel):
    name: str
    status: Literal["ok", "failed"]
    outcomes: tuple[dict[str, JsonValue], ...] = ()
    """What each rule, monitor or detector did (its outcome as JSON)."""
    message: str = ""


class SweepReport(CoreModel):
    sweep_id: str
    started_at: datetime
    finished_at: datetime
    detectors: tuple[StageReport, ...]
    findings: int
    """Open findings after detection."""
    validated: dict[str, int]
    """Re-validated in this sweep, by status (verified, mismatch...)."""
    verdicts: dict[str, int]
    """Judged in this sweep, by decision."""
    failures: tuple[str, ...] = ()
    """Findings that couldn't be re-validated or judged, with why."""

    @property
    def ok(self) -> bool:
        return not self.failures and all(d.status == "ok" for d in self.detectors)


class Sweep:
    def __init__(
        self,
        detectors: Sequence[tuple[str, Callable[[], Detector]]],
        validator: EvidenceValidator,
        laya: Laya,
        insights: InsightsService,
        audit: AuditLog,
        clock: Clock,
    ) -> None:
        """``detectors``: (name, factory) pairs; a factory that fails (a bad rules file) is
        that stage failing, not the sweep."""
        self._detectors = tuple(detectors)
        self._validator = validator
        self._laya = laya
        self._insights = insights
        self._audit = audit
        self._clock = clock

    async def run(self, model: Callable[[], Awaitable[SemanticModel]]) -> SweepReport:
        sweep_id = f"sweep-{uuid4().hex[:12]}"
        started = self._clock.now()
        stages = [await self._detect(name, make, model) for name, make in self._detectors]
        pending = await self._unchecked()
        validated: Counter[str] = Counter()
        verdicts: Counter[str] = Counter()
        failures: list[str] = []
        for finding in pending:
            try:
                checked = await self._validator.validate(finding.id)
                validated[checked.validation.status if checked.validation else "none"] += 1
                judged = await self._laya.review(finding.id)
                verdicts[judged.verdict.decision.value if judged.verdict else "none"] += 1
            except HarnessError as exc:
                failures.append(f"{finding.id}: {exc}")
        report = SweepReport(
            sweep_id=sweep_id,
            started_at=started,
            finished_at=self._clock.now(),
            detectors=tuple(stages),
            findings=len(await self._open()),
            validated=dict(validated),
            verdicts=dict(verdicts),
            failures=tuple(failures),
        )
        await self._record(report)
        return report

    async def _detect(
        self,
        name: str,
        make: Callable[[], Detector],
        model: Callable[[], Awaitable[SemanticModel]],
    ) -> StageReport:
        try:
            outcomes = await make().run(await model())
        except (HarnessError, OSError, ValueError) as exc:
            return StageReport(name=name, status="failed", message=str(exc))
        return StageReport(
            name=name,
            status="ok",
            outcomes=tuple(o.model_dump(mode="json") for o in outcomes),
        )

    async def _open(self) -> list[Finding]:
        found: list[Finding] = []
        offset = 0
        while True:
            page = await self._insights.inbox(
                FindingQuery(statuses=OPEN, limit=PAGE, offset=offset)
            )
            found += page.items
            offset += PAGE
            if offset >= page.total:
                return found

    async def _unchecked(self) -> list[Finding]:
        """Open findings whose evidence hasn't been re-run since they were last found."""
        return [f for f in await self._open() if f.validation is None]

    async def _record(self, report: SweepReport) -> None:
        details: dict[str, Any] = {
            "findings": report.findings,
            "validated": report.validated,
            "verdicts": report.verdicts,
            "detectors": {d.name: d.status for d in report.detectors},
            "failures": len(report.failures),
        }
        await self._audit.record(
            AuditEntry(
                entry_id=uuid4().hex,
                at=report.finished_at,
                actor=ACTOR,
                action="insights.sweep.completed",
                subject=report.sweep_id,
                details=details,
            )
        )
