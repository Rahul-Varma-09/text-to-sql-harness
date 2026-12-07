"""The review queue (P2.3): what needs a person, most consequential doubt first, decided one at a
time or in bulk, and re-reviewed as a diff when something a person decided changes.

**Ranking.** Every artifact tiered ``review`` is ranked by ``impact x uncertainty``: impact from
the join graph (P2.1; unknown counts as 1) times ``1 - confidence`` (no confidence counts as
fully uncertain). A doubtful join that 60 tables rely on comes before a doubtful description
of one column. Ties go to the higher impact, then the subject.

**Decisions.** Approve or reject any number of artifacts in one call. Each carries the version
the reviewer saw: if the artifact changed since, that item is reported ``conflict`` and left
alone, so nobody approves what they didn't see. A decision records the reviewer as the author
and their note as the reason; scoring and tiering never touch it again (P2.2).

**Leftovers** (P9.7) are what ingestion couldn't settle on its own: artifacts tiered
``provisional``, ``review`` or ``hidden`` whose subject still exists (stale ones are left out),
ranked the same way. ``leftovers`` lists them for the Metadata Steward, read-only.

**Re-review.** When a decided artifact's conclusion changes (a stage proposes a different
payload), tiering sends it back to ``review`` whatever its confidence, and the item carries a
diff against the decided version: only what changed, not the whole artifact again.
"""

from collections.abc import Mapping, Sequence
from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, JsonValue, NonNegativeInt, PositiveInt

from harness.core import (
    Artifact,
    ArtifactDraft,
    ArtifactRevision,
    ArtifactStatus,
    CatalogStore,
    Clock,
    CoreModel,
    EvidenceItem,
)
from harness.knowledge.grouping import is_stale

DECIDED = frozenset({ArtifactStatus.APPROVED, ArtifactStatus.REJECTED})
LEFTOVER = frozenset({ArtifactStatus.PROVISIONAL, ArtifactStatus.REVIEW, ArtifactStatus.HIDDEN})
"""What ingestion left unsettled: shown with a caveat, waiting for a person, or kept back."""


class Decision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"

    @property
    def status(self) -> ArtifactStatus:
        return ArtifactStatus.APPROVED if self is Decision.APPROVE else ArtifactStatus.REJECTED


class FieldChange(CoreModel):
    field: str
    """A payload field (nested ones dotted, e.g. ``to.object``), or ``confidence``."""
    before: JsonValue
    after: JsonValue


class ReviewDiff(CoreModel):
    """What changed since a person last decided this artifact."""

    since_version: PositiveInt
    since_status: ArtifactStatus
    decided_by: str
    decided_at: AwareDatetime
    changes: tuple[FieldChange, ...]
    evidence_added: tuple[str, ...]
    evidence_removed: tuple[str, ...]


class ReviewItem(CoreModel):
    artifact_id: str
    source_id: str
    kind: str
    subject: str
    payload: dict[str, JsonValue]
    status: ArtifactStatus
    confidence: float | None
    impact: float | None
    priority: float
    """``impact x uncertainty``: the queue's order, highest first."""
    version: PositiveInt
    updated_at: AwareDatetime
    updated_by: str
    reason: str
    """Why it is here (the latest revision's reason, e.g. its tier)."""
    evidence: tuple[EvidenceItem, ...]
    diff: ReviewDiff | None
    """Set for a re-review: the changes since the last decision."""


class ReviewPage(CoreModel):
    total: NonNegativeInt
    items: tuple[ReviewItem, ...]


class DecisionItem(CoreModel):
    artifact_id: str
    version: PositiveInt
    """The version the reviewer saw; a newer one means they haven't seen the change."""


class DecisionResult(CoreModel):
    artifact_id: str
    outcome: Literal["decided", "unchanged", "conflict", "not_found"]
    status: ArtifactStatus | None = None
    version: PositiveInt | None = None
    """The artifact's version after the call."""


def priority(artifact: Artifact) -> float:
    impact = artifact.impact if artifact.impact is not None else 1.0
    uncertainty = 1.0 - (artifact.confidence if artifact.confidence is not None else 0.0)
    return round(impact * uncertainty, 4)


def _rank(artifact: Artifact) -> tuple[float, float, str, str]:
    return (-priority(artifact), -(artifact.impact or 0.0), artifact.subject, artifact.artifact_id)


def last_decision(history: Sequence[ArtifactRevision]) -> ArtifactRevision | None:
    """The revision of a person's latest decision, when the artifact has moved on from it
    (the current version is not that decision)."""
    if not history or history[-1].status in DECIDED:
        return None
    return next((r for r in reversed(history) if r.status in DECIDED), None)


def _flatten(value: Mapping[str, JsonValue], prefix: str = "") -> dict[str, JsonValue]:
    flat: dict[str, JsonValue] = {}
    for key, item in value.items():
        name = f"{prefix}{key}"
        if isinstance(item, dict):
            flat.update(_flatten(item, f"{name}."))
        else:
            flat[name] = item
    return flat


def diff(decided: ArtifactRevision, current: ArtifactRevision) -> ReviewDiff:
    before, after = _flatten(decided.payload), _flatten(current.payload)
    changes = [
        FieldChange(field=name, before=before.get(name), after=after.get(name))
        for name in sorted(before.keys() | after.keys())
        if before.get(name) != after.get(name)
    ]
    if decided.confidence != current.confidence:
        changes.append(
            FieldChange(field="confidence", before=decided.confidence, after=current.confidence)
        )
    old = {e.kind for e in decided.evidence}
    new = {e.kind for e in current.evidence}
    return ReviewDiff(
        since_version=decided.version,
        since_status=decided.status,
        decided_by=decided.changed_by,
        decided_at=decided.changed_at,
        changes=tuple(changes),
        evidence_added=tuple(sorted(new - old)),
        evidence_removed=tuple(sorted(old - new)),
    )


class ReviewQueue:
    def __init__(self, catalog: CatalogStore, clock: Clock) -> None:
        self._catalog = catalog
        self._clock = clock

    async def _in_review(self, source_id: str | None, kind: str | None) -> list[Artifact]:
        sources = (
            [source_id]
            if source_id is not None
            else [s.source_id for s in await self._catalog.list_sources()]
        )
        found: list[Artifact] = []
        for sid in sources:
            found += await self._catalog.list_artifacts(
                sid, kind=kind, status=ArtifactStatus.REVIEW
            )
        return found

    async def leftovers(
        self,
        source_id: str,
        *,
        kind: str | None = None,
        statuses: frozenset[ArtifactStatus] = LEFTOVER,
        limit: int = 50,
        offset: int = 0,
    ) -> ReviewPage:
        """The source's leftovers (any of ``statuses``, all within ``LEFTOVER``), highest
        priority first; stale artifacts (their subject is gone) are left out."""
        wanted = statuses & LEFTOVER
        found = [
            a
            for a in await self._catalog.list_artifacts(source_id, kind=kind)
            if a.status in wanted and not is_stale(a)
        ]
        ranked = sorted(found, key=_rank)
        window = ranked[offset : offset + limit]
        return ReviewPage(total=len(ranked), items=tuple([await self._item(a) for a in window]))

    async def page(
        self,
        *,
        source_id: str | None = None,
        kind: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> ReviewPage:
        """The queue, highest priority first."""
        ranked = sorted(await self._in_review(source_id, kind), key=_rank)
        window = ranked[offset : offset + limit]
        return ReviewPage(total=len(ranked), items=tuple([await self._item(a) for a in window]))

    async def item(self, artifact_id: str) -> ReviewItem | None:
        artifact = await self._catalog.get_artifact(artifact_id)
        return await self._item(artifact) if artifact is not None else None

    async def _item(self, artifact: Artifact) -> ReviewItem:
        history = await self._catalog.artifact_history(artifact.artifact_id)
        current = history[-1] if history else None
        decided = last_decision(history)
        return ReviewItem(
            artifact_id=artifact.artifact_id,
            source_id=artifact.source_id,
            kind=artifact.kind,
            subject=artifact.subject,
            payload=artifact.payload,
            status=artifact.status,
            confidence=artifact.confidence,
            impact=artifact.impact,
            priority=priority(artifact),
            version=artifact.version,
            updated_at=artifact.updated_at,
            updated_by=artifact.updated_by,
            reason=current.reason if current else "",
            evidence=current.evidence if current else (),
            diff=diff(decided, current) if decided and current else None,
        )

    async def decide(
        self,
        items: Sequence[DecisionItem],
        decision: Decision,
        *,
        actor: str,
        note: str = "",
    ) -> list[DecisionResult]:
        """Approve or reject each artifact at the version the reviewer saw."""
        results = []
        now = self._clock.now()
        for item in items:
            artifact = await self._catalog.get_artifact(item.artifact_id)
            if artifact is None or is_stale(artifact):
                results.append(DecisionResult(artifact_id=item.artifact_id, outcome="not_found"))
                continue
            if artifact.version != item.version:
                results.append(
                    DecisionResult(
                        artifact_id=item.artifact_id,
                        outcome="conflict",
                        status=artifact.status,
                        version=artifact.version,
                    )
                )
                continue
            if artifact.status is decision.status:
                results.append(
                    DecisionResult(
                        artifact_id=item.artifact_id,
                        outcome="unchanged",
                        status=artifact.status,
                        version=artifact.version,
                    )
                )
                continue
            history = await self._catalog.artifact_history(artifact.artifact_id)
            saved = await self._catalog.save_artifact(
                ArtifactDraft(
                    source_id=artifact.source_id,
                    kind=artifact.kind,
                    subject=artifact.subject,
                    payload=artifact.payload,
                    status=decision.status,
                    confidence=artifact.confidence,
                    impact=artifact.impact,
                    updated_by=actor,
                    reason=note.strip() or f"{decision.status.value} by a reviewer",
                ),
                history[-1].evidence if history else [],
                now,
            )
            results.append(
                DecisionResult(
                    artifact_id=item.artifact_id,
                    outcome="decided",
                    status=saved.status,
                    version=saved.version,
                )
            )
        return results
