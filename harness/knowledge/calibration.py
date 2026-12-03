"""Threshold recalibration (P2.4): what people's decisions say about the tier thresholds.

Every approve or reject is a labelled example: the confidence the artifact had, and whether a
person agreed with it. Spot checks (a sample of would-be auto-accepted artifacts sent to review)
make sure the high-confidence end is labelled too, not just what tiering already doubted.

- ``CONF_HIGH`` should be the **lowest** confidence at which people can be trusted to agree with
  at least ``INGEST_TARGET_PRECISION`` of everything at or above it. "Trusted" means the lower
  end of the 95% Wilson score interval of the observed agreement, so a handful of lucky
  approvals can't lower the bar.
- ``CONF_LOW`` should be the **highest** confidence below which people agree with at most
  ``INGEST_HIDE_PRECISION`` of what is there (the upper Wilson bound): hiding those loses little.
- Fewer than ``INGEST_RECALIBRATION_MIN_SAMPLES`` decisions on a side: keep the current value.

Thresholds come from settings, so this recommends; a person changes ``.env``. The job stores
each report as a ``calibration`` artifact, so reports have a history.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import AwareDatetime, JsonValue, NonNegativeInt

from harness.core import ArtifactDraft, ArtifactStatus, CatalogStore, Clock, CoreModel
from harness.knowledge.review import DECIDED
from harness.knowledge.scoring import SPOT_CHECK

ARTIFACT_KIND = "calibration"
SUBJECT = "tier-thresholds"
UPDATED_BY = "job:recalibration"
Z_95 = 1.959964


def wilson(agreed: int, total: int, z: float = Z_95) -> tuple[float, float]:
    """The Wilson score interval of ``agreed / total`` (both bounds 0..1)."""
    if total == 0:
        return 0.0, 1.0
    p = agreed / total
    denominator = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denominator
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return max(0.0, centre - margin), min(1.0, centre + margin)


@dataclass(frozen=True)
class Label:
    confidence: float
    agreed: bool
    """Approved: the evidence was right. Rejected: it wasn't."""
    spot_check: bool = False


class ThresholdAdvice(CoreModel):
    current: float
    recommended: float
    changed: bool
    samples: NonNegativeInt
    """Decisions on the relevant side of the recommended threshold."""
    agreement: float | None
    bound: float | None
    """The Wilson bound compared with the target."""
    why: str


class CalibrationReport(CoreModel):
    source_id: str
    computed_at: AwareDatetime
    decisions: NonNegativeInt
    spot_checks: NonNegativeInt
    spot_check_agreement: float | None
    """How often people agreed with a spot-checked would-be auto-accept."""
    target_precision: float
    hide_precision: float
    min_samples: NonNegativeInt
    conf_high: ThresholdAdvice
    conf_low: ThresholdAdvice


def recommend_high(
    labels: Sequence[Label], *, current: float, target: float, min_samples: int
) -> ThresholdAdvice:
    above_all = len(labels)
    for threshold in sorted({label.confidence for label in labels}):
        above = [label for label in labels if label.confidence >= threshold]
        if len(above) < min_samples:
            break  # higher thresholds only have fewer decisions
        agreed = sum(label.agreed for label in above)
        low, _ = wilson(agreed, len(above))
        if low >= target:
            return ThresholdAdvice(
                current=current,
                recommended=threshold,
                changed=threshold != current,
                samples=len(above),
                agreement=round(agreed / len(above), 4),
                bound=round(low, 4),
                why=(
                    f"people agreed with {agreed} of {len(above)} decisions at confidence "
                    f">= {threshold:g}; the 95% lower bound {low:.3f} reaches {target:g}"
                ),
            )
    why = (
        f"only {above_all} decisions; at least {min_samples} are needed"
        if above_all < min_samples
        else f"no confidence level reaches {target:g} agreement with {min_samples}+ decisions"
    )
    return ThresholdAdvice(
        current=current,
        recommended=current,
        changed=False,
        samples=above_all,
        agreement=None,
        bound=None,
        why=f"keep: {why}",
    )


def recommend_low(
    labels: Sequence[Label], *, current: float, ceiling: float, below_high: float, min_samples: int
) -> ThresholdAdvice:
    for threshold in sorted({label.confidence for label in labels} | {current}, reverse=True):
        if threshold > below_high:
            continue  # CONF_LOW never exceeds CONF_HIGH
        below = [label for label in labels if label.confidence < threshold]
        if len(below) < min_samples:
            continue  # lower thresholds only have fewer decisions below them
        agreed = sum(label.agreed for label in below)
        _, high = wilson(agreed, len(below))
        if high <= ceiling:
            return ThresholdAdvice(
                current=current,
                recommended=threshold,
                changed=threshold != current,
                samples=len(below),
                agreement=round(agreed / len(below), 4),
                bound=round(high, 4),
                why=(
                    f"people agreed with {agreed} of {len(below)} decisions at confidence "
                    f"< {threshold:g}; the 95% upper bound {high:.3f} stays within {ceiling:g}"
                ),
            )
    return ThresholdAdvice(
        current=current,
        recommended=current,
        changed=False,
        samples=sum(label.confidence < current for label in labels),
        agreement=None,
        bound=None,
        why=f"keep: no confidence level with {min_samples}+ decisions below it is mostly rejected",
    )


class Calibrator:
    def __init__(
        self,
        catalog: CatalogStore,
        clock: Clock,
        *,
        conf_high: float,
        conf_low: float,
        target_precision: float,
        hide_precision: float,
        min_samples: int,
    ) -> None:
        self._catalog = catalog
        self._clock = clock
        self._high, self._low = conf_high, conf_low
        self._target, self._hide = target_precision, hide_precision
        self._min = min_samples

    async def labels(self, source_id: str) -> list[Label]:
        """Every decided artifact's confidence at the decision, and the decision."""
        found = []
        for artifact in await self._catalog.list_artifacts(source_id):
            if artifact.status not in DECIDED or artifact.kind == ARTIFACT_KIND:
                continue
            history = await self._catalog.artifact_history(artifact.artifact_id)
            index = next(
                (i for i in range(len(history) - 1, -1, -1) if history[i].status in DECIDED), None
            )
            if index is None or history[index].confidence is None:
                continue
            before = history[index - 1].reason if index > 0 else ""
            found.append(
                Label(
                    confidence=history[index].confidence or 0.0,
                    agreed=history[index].status is ArtifactStatus.APPROVED,
                    spot_check=before.startswith(SPOT_CHECK),
                )
            )
        return found

    async def report(self, source_id: str) -> CalibrationReport:
        labels = await self.labels(source_id)
        spot = [label for label in labels if label.spot_check]
        high = recommend_high(
            labels, current=self._high, target=self._target, min_samples=self._min
        )
        low = recommend_low(
            labels,
            current=self._low,
            ceiling=self._hide,
            below_high=high.recommended,
            min_samples=self._min,
        )
        return CalibrationReport(
            source_id=source_id,
            computed_at=self._clock.now(),
            decisions=len(labels),
            spot_checks=len(spot),
            spot_check_agreement=(
                round(sum(label.agreed for label in spot) / len(spot), 4) if spot else None
            ),
            target_precision=self._target,
            hide_precision=self._hide,
            min_samples=self._min,
            conf_high=high,
            conf_low=low,
        )

    async def record(self, source_id: str) -> CalibrationReport:
        """Compute and store the report (the scheduled job). A report with the same
        recommendations and counts as the last one adds no version."""
        report = await self.report(source_id)
        payload: dict[str, JsonValue] = report.model_dump(mode="json", exclude={"computed_at"})
        await self._catalog.save_artifact(
            ArtifactDraft(
                source_id=source_id,
                kind=ARTIFACT_KIND,
                subject=SUBJECT,
                payload=payload,
                status=ArtifactStatus.PROPOSED,
                confidence=None,
                updated_by=UPDATED_BY,
                reason="recommended tier thresholds from reviewed decisions",
            ),
            [],
            report.computed_at,
        )
        return report
