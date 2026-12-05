"""FindingStore port (P7.1): the insights store. Findings are kept by fingerprint (the same
finding found again updates the one stored) and listed ranked by ``rank_key``."""

from datetime import datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable
from uuid import UUID

from pydantic import Field, NonNegativeInt, PositiveFloat, PositiveInt

from harness.core._base import CoreModel, Identifier
from harness.core.finding import (
    Disposition,
    Finding,
    FindingCategory,
    FindingKind,
    FindingStatus,
    Validation,
    Verdict,
    VerdictDecision,
)

NO_VERDICT = "none"
"""``FindingQuery.verdict`` value for findings Laya hasn't decided yet."""


class FindingQuery(CoreModel):
    category: FindingCategory | None = None
    kind: FindingKind | None = None
    domains: frozenset[Identifier] | None = None
    """Only these domains (a Domain Head's); none: every domain."""
    statuses: frozenset[FindingStatus] | None = None
    verdict: VerdictDecision | None = None
    no_verdict: bool = False
    """Only findings without a verdict yet (overrides ``verdict``)."""
    min_impact: Decimal | None = Field(default=None, ge=0)
    """Only findings whose |impact| is at least this (findings without one are left out)."""
    limit: PositiveInt = 50
    offset: NonNegativeInt = 0


class FindingPage(CoreModel):
    total: NonNegativeInt
    """How many match, across all pages."""
    items: tuple[Finding, ...]


@runtime_checkable
class FindingStore(Protocol):
    async def record(self, finding: Finding) -> Finding:
        """Store ``finding``. One with the same fingerprint already stored is updated
        instead: it keeps its id, first sighting, disposition and (unless the new one has
        one) verdict; it takes the new evidence, impact, confidence, title, summary,
        detector version and ``detected_at``, and ``times_seen`` goes up by one."""
        ...

    async def get(self, finding_id: UUID) -> Finding | None: ...

    async def page(
        self, query: FindingQuery, *, now: datetime, half_life_h: PositiveFloat
    ) -> FindingPage:
        """Matching findings ranked by ``rank_key`` at ``now``, one page of them."""
        ...

    async def set_disposition(self, finding_id: UUID, disposition: Disposition) -> Finding:
        """Accept or dismiss (``NotFoundError`` for an unknown id). A later call replaces an
        earlier one."""
        ...

    async def set_verdict(self, finding_id: UUID, verdict: Verdict) -> Finding:
        """Laya's verdict (P7.7); ``NotFoundError`` for an unknown id."""
        ...

    async def set_validation(self, finding_id: UUID, validation: Validation) -> Finding:
        """The evidence's latest re-run (P7.6); ``NotFoundError`` for an unknown id. Recording
        the finding again (new evidence) clears it."""
        ...
