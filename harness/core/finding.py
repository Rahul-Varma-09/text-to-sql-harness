"""Finding: one actionable output of the insights module (P7), with its evidence and verdict."""

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, NonNegativeInt, model_validator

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


class Evidence(CoreModel):
    """Enough to recompute the claim independently (P7.6 re-validation)."""

    ir: QueryIR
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
    status: FindingStatus = FindingStatus.NEW

    @model_validator(mode="after")
    def _category_fits_kind(self) -> Self:
        fixed = _FIXED_CATEGORY.get(self.kind)
        if fixed is not None and self.category is not fixed:
            raise ValueError(f"a {self.kind} finding is always category {fixed}")
        return self
