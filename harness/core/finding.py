"""Finding: one actionable output of the insights module (P7), with its evidence and verdict.

The same finding found again (by a later sweep) is the same ``fingerprint``: kind, detector,
domain, metrics, segment and the detector's ``key`` (the period, the rule). The store updates
it instead of adding another, so the inbox never fills with repeats. ``rank_key`` orders the
inbox (P7.1): what is at stake first.
"""

import hashlib
import json
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID, uuid4

from pydantic import (
    AwareDatetime,
    Field,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    model_validator,
)

from harness.core._base import CoreModel, CurrencyCode, Identifier, Member, NonEmptyStr, Scalar
from harness.core.query_ir import QueryIR


class FindingCategory(StrEnum):
    MISTAKE = "mistake"  # execution mistakes: something is wrong and costs money
    GROWTH = "growth"  # an opportunity to grow


class FindingKind(StrEnum):
    INVARIANT_VIOLATION = "invariant_violation"
    ANOMALY = "anomaly"
    CHANGE_EXPLANATION = "change_explanation"
    GROWTH_OPPORTUNITY = "growth_opportunity"


_FIXED_CATEGORY = {
    FindingKind.INVARIANT_VIOLATION: FindingCategory.MISTAKE,
    FindingKind.GROWTH_OPPORTUNITY: FindingCategory.GROWTH,
}


class FindingStatus(StrEnum):
    NEW = "new"
    ACCEPTED = "accepted"
    DISMISSED = "dismissed"


class VerdictDecision(StrEnum):
    APPROVE = "approve"
    HOLD = "hold"  # needs a human
    REJECT = "reject"


class Verdict(CoreModel):
    """Laya's decision on a finding, with the rules that produced it."""

    decision: VerdictDecision
    rule_ids: tuple[NonEmptyStr, ...] = Field(min_length=1)
    reasons: tuple[NonEmptyStr, ...] = Field(min_length=1)
    decided_at: AwareDatetime
    version: str = ""
    """The ruleset version that decided, so the verdict traces to its rules."""


class MeasureKind(StrEnum):
    VALUE = "value"
    """The metric's value in the result's one row."""
    RATIO = "ratio"
    """``metric`` / ``per`` in the result's one row."""
    PER_SAMPLE = "per_sample"
    """The metric's value / ``sample_size`` (a cohort's activity per member)."""
    PAIRS = "pairs"
    """Baskets (``basket`` values) holding both ``items`` of ``dimension`` (lines of ``metric``)."""
    SHARE_TREND = "share_trend"
    """``items[0]``'s share of ``metric`` across ``dimension``, per period of the query's
    granularity, at the last period of a Theil-Sen line through them."""


_MEASURE_NEEDS: dict[MeasureKind, tuple[str, ...]] = {
    MeasureKind.VALUE: (),
    MeasureKind.RATIO: ("per",),
    MeasureKind.PER_SAMPLE: (),
    MeasureKind.PAIRS: ("dimension", "basket"),
    MeasureKind.SHARE_TREND: ("dimension",),
}


class Measure(CoreModel):
    """How ``Evidence.observed`` comes from the evidence query's result, so it can be
    recomputed by someone who doesn't trust the detector (P7.6)."""

    kind: MeasureKind
    metric: Member
    per: Member | None = None
    dimension: Member | None = None
    basket: Member | None = None
    items: tuple[Scalar | None, ...] = ()

    @model_validator(mode="after")
    def _complete(self) -> Self:
        missing = [f for f in _MEASURE_NEEDS[self.kind] if getattr(self, f) is None]
        if missing:
            raise ValueError(f"a {self.kind} measure needs {', '.join(missing)}")
        wanted = {MeasureKind.PAIRS: 2, MeasureKind.SHARE_TREND: 1}.get(self.kind, 0)
        if len(self.items) != wanted:
            raise ValueError(f"a {self.kind} measure names {wanted} item(s)")
        return self


class Evidence(CoreModel):
    """Enough to recompute the claim independently (P7.6 re-validation)."""

    ir: QueryIR
    measure: Measure | None = None
    """How ``observed`` is computed from ``ir``'s result; none (evidence from before P7.6):
    the value of the query's one metric, when it has one and no dimensions."""
    observed: float
    expected: float | None = None
    sample_size: NonNegativeInt
    as_of: AwareDatetime
    """Freshness of the data the claim was computed from."""
    result_hash: NonEmptyStr
    """Hash of the result rows; re-validation must reproduce it."""


class Impact(CoreModel):
    amount: Decimal
    currency: CurrencyCode
    basis: NonEmptyStr
    """How the amount was estimated, in words a business owner can check."""


ValidationStatus = Literal["verified", "mismatch", "unverifiable", "failed"]


class EvidenceCheck(CoreModel):
    """One piece of evidence, re-run."""

    index: NonNegativeInt
    status: ValidationStatus
    observed: float
    recomputed: float | None = None
    message: str = ""


class Validation(CoreModel):
    """The evidence re-run independently (P7.6): ``verified`` when every piece reproduces
    its number; ``mismatch`` when one doesn't (tampered, or the data changed since);
    ``unverifiable`` when one can't be recomputed; ``failed`` when a query didn't run."""

    status: ValidationStatus
    checks: tuple[EvidenceCheck, ...] = Field(min_length=1)
    checked_at: AwareDatetime
    tolerance: Annotated[float, Field(ge=0)]


class Disposition(CoreModel):
    """A person's call on a finding: accepted (worth acting on) or dismissed. These are the
    labels the agreement eval compares Laya's verdicts with."""

    status: FindingStatus
    by: NonEmptyStr
    """``user:<id>``."""
    at: AwareDatetime
    note: str = ""

    @model_validator(mode="after")
    def _decided(self) -> Self:
        if self.status is FindingStatus.NEW:
            raise ValueError("a disposition accepts or dismisses; it can't make a finding new")
        return self


class Finding(CoreModel):
    id: UUID = Field(default_factory=uuid4)
    kind: FindingKind
    category: FindingCategory
    domain: Identifier
    title: NonEmptyStr
    summary: NonEmptyStr
    metrics: tuple[Member, ...] = Field(min_length=1)
    segment: dict[Member, Scalar] = Field(default_factory=dict)
    """Dimension values that scope the finding, e.g. {"stores.city": "Pune"}."""
    evidence: tuple[Evidence, ...] = Field(min_length=1)
    impact: Impact | None = None
    confidence: Annotated[float, Field(ge=0.0, le=1.0)]
    detector: Identifier
    detector_version: NonEmptyStr
    detected_at: AwareDatetime
    verdict: Verdict | None = None
    validation: Validation | None = None
    """The latest independent re-run of the evidence; a new sighting (new evidence) clears it."""
    status: FindingStatus = FindingStatus.NEW
    key: str = ""
    """What tells this finding apart from others of its detector on the same metrics and
    segment: the period (``2026-W47``), the rule id. Part of the fingerprint."""
    first_seen_at: AwareDatetime | None = None
    """When it was first detected (the store sets it); ``detected_at`` is the latest."""
    times_seen: PositiveInt = 1
    disposition: Disposition | None = None

    @model_validator(mode="after")
    def _category_fits_kind(self) -> Self:
        fixed = _FIXED_CATEGORY.get(self.kind)
        if fixed is not None and self.category is not fixed:
            raise ValueError(f"a {self.kind} finding is always category {fixed}")
        return self

    @model_validator(mode="after")
    def _status_fits_disposition(self) -> Self:
        decided = self.disposition.status if self.disposition else FindingStatus.NEW
        if self.status is not decided:
            raise ValueError("status is new until a disposition accepts or dismisses it")
        return self

    @property
    def fingerprint(self) -> str:
        identity = {
            "kind": self.kind.value,
            "detector": self.detector,
            "domain": self.domain,
            "metrics": sorted(self.metrics),
            "segment": sorted((k, str(v)) for k, v in self.segment.items()),
            "key": self.key,
        }
        canonical = json.dumps(identity, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


# ------------------------------------------------------------------ ranking (P7.1)


def freshness(finding: Finding, now: datetime, half_life_h: PositiveFloat) -> float:
    """1 when just detected, halving every ``half_life_h`` hours."""
    age_h = max(0.0, (now - finding.detected_at).total_seconds() / 3600)
    return float(0.5 ** (age_h / half_life_h))


def rank_score(finding: Finding, now: datetime, half_life_h: PositiveFloat) -> float:
    """What is at stake, as likely as it is, as fresh as it is: |impact| x confidence x
    freshness (1 x ... for a finding with no money estimate)."""
    value = abs(float(finding.impact.amount)) if finding.impact else 1.0
    return value * finding.confidence * freshness(finding, now, half_life_h)


def rank_key(
    finding: Finding, now: datetime, half_life_h: PositiveFloat
) -> tuple[bool, float, bool, float, str]:
    """Sort key for the inbox, best first: findings with a money estimate before those
    without, then by ``rank_score``, mistakes before growth, newer first, then id."""
    return (
        finding.impact is None,
        -rank_score(finding, now, half_life_h),
        finding.category is not FindingCategory.MISTAKE,
        -finding.detected_at.timestamp(),
        str(finding.id),
    )
