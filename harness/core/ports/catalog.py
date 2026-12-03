"""CatalogStore port: the metadata store behind knowledge ingestion (P1) and review (P2).

What it holds, per source:

- the source itself and its ingest runs (each with the schema hash it saw);
- objects and their columns as last introspected, with an object hash for incremental runs
  and the runs that first and last saw them (removed objects are kept, marked removed);
- the latest column profiles per object;
- artifacts: anything derived about the catalog (a column group, a relationship, a
  description), keyed by (source, kind, subject), versioned, each version with its evidence.

Artifact versions: saving content identical to the current version (payload, status,
scores and evidence) returns it unchanged; any change creates the next version and keeps
the previous one in the history. That is what makes "diff-only re-review" (P2.3) possible.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Protocol, runtime_checkable

from pydantic import AwareDatetime, Field, JsonValue, PositiveInt

from harness.core._base import CoreModel, Identifier, NonEmptyStr
from harness.core.ports.source import ColumnProfile, ObjectRef, SourceObject

Score = Annotated[float, Field(ge=0.0, le=1.0)]


class CatalogSource(CoreModel):
    source_id: Identifier
    engine: Identifier
    display_name: NonEmptyStr
    description: str = ""
    created_at: AwareDatetime
    updated_at: AwareDatetime


class RunStatus(StrEnum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class IngestRun(CoreModel):
    run_id: NonEmptyStr
    source_id: Identifier
    started_at: AwareDatetime
    finished_at: AwareDatetime | None = None
    status: RunStatus = RunStatus.RUNNING
    schema_hash: NonEmptyStr | None = None
    stats: dict[str, JsonValue] = Field(default_factory=dict)
    error: str | None = None


class CatalogObject(CoreModel):
    object_id: NonEmptyStr
    source_id: Identifier
    object: SourceObject
    object_hash: NonEmptyStr
    """Hash of the introspected definition; unchanged hash means nothing to re-run (P1.5)."""
    first_seen_run: NonEmptyStr
    last_seen_run: NonEmptyStr
    removed_in_run: NonEmptyStr | None = None


class StoredProfile(CoreModel):
    object_id: NonEmptyStr
    run_id: NonEmptyStr
    profile: ColumnProfile
    profiled_at: AwareDatetime


class ArtifactStatus(StrEnum):
    PROPOSED = "proposed"
    AUTO_ACCEPTED = "auto_accepted"
    PROVISIONAL = "provisional"
    REVIEW = "review"
    HIDDEN = "hidden"
    APPROVED = "approved"
    REJECTED = "rejected"


class EvidenceItem(CoreModel):
    """One reason to believe an artifact: a declared key, a name match, a value overlap..."""

    kind: Identifier
    score: Score
    details: dict[str, JsonValue] = Field(default_factory=dict)
    observed_at: AwareDatetime
    run_id: NonEmptyStr | None = None


class ArtifactDraft(CoreModel):
    """What a producer wants an artifact to say; the store assigns identity and version."""

    source_id: Identifier
    kind: Identifier
    subject: NonEmptyStr
    """Stable key within (source, kind), e.g. ``orders.customer_id->customers.customer_id``."""
    payload: dict[str, JsonValue]
    status: ArtifactStatus = ArtifactStatus.PROPOSED
    confidence: Score | None = None
    impact: Annotated[float, Field(ge=0.0)] | None = None
    updated_by: NonEmptyStr
    reason: str = ""


class Artifact(CoreModel):
    artifact_id: NonEmptyStr
    source_id: Identifier
    kind: Identifier
    subject: NonEmptyStr
    payload: dict[str, JsonValue]
    status: ArtifactStatus
    confidence: Score | None
    impact: Annotated[float, Field(ge=0.0)] | None
    version: PositiveInt
    content_hash: NonEmptyStr
    created_at: AwareDatetime
    updated_at: AwareDatetime
    updated_by: NonEmptyStr


class ArtifactRevision(CoreModel):
    artifact_id: NonEmptyStr
    version: PositiveInt
    payload: dict[str, JsonValue]
    status: ArtifactStatus
    confidence: Score | None
    impact: Annotated[float, Field(ge=0.0)] | None
    content_hash: NonEmptyStr
    changed_at: AwareDatetime
    changed_by: NonEmptyStr
    reason: str
    evidence: tuple[EvidenceItem, ...]


def artifact_content_hash(
    payload: dict[str, JsonValue],
    status: ArtifactStatus,
    confidence: float | None,
    impact: float | None,
    evidence: Sequence[EvidenceItem],
) -> str:
    """Identity of an artifact version's content. Evidence order doesn't matter; when it was
    observed doesn't either, so re-observing the same evidence is not a new version."""
    canonical = {
        "payload": payload,
        "status": status.value,
        "confidence": confidence,
        "impact": impact,
        "evidence": sorted(
            ({"kind": e.kind, "score": e.score, "details": e.details} for e in evidence),
            key=lambda e: json.dumps(e, sort_keys=True),
        ),
    }
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@runtime_checkable
class CatalogStore(Protocol):
    # ---------------------------------------------------------------- sources and runs

    async def upsert_source(self, source: CatalogSource) -> None: ...

    async def get_source(self, source_id: str) -> CatalogSource | None: ...

    async def list_sources(self) -> Sequence[CatalogSource]:
        """Ordered by source_id."""
        ...

    async def add_run(self, run: IngestRun) -> None:
        """``ConflictError`` if the run id exists; ``NotFoundError`` for an unknown source."""
        ...

    async def update_run(self, run: IngestRun) -> None:
        """Replace by run_id; ``NotFoundError`` if absent."""
        ...

    async def get_run(self, run_id: str) -> IngestRun | None: ...

    async def latest_run(self, source_id: str, status: RunStatus | None = None) -> IngestRun | None:
        """Most recently started run of the source, optionally only with ``status``."""
        ...

    # ---------------------------------------------------------------- objects and profiles

    async def put_object(self, obj: CatalogObject) -> CatalogObject:
        """Insert, or replace the object with the same (source, namespace, name), keeping
        its original object_id and first_seen_run. Returns what was stored."""
        ...

    async def get_object(self, source_id: str, ref: ObjectRef) -> CatalogObject | None: ...

    async def list_objects(
        self, source_id: str, *, include_removed: bool = False
    ) -> Sequence[CatalogObject]:
        """Ordered by namespace, then name."""
        ...

    async def mark_removed(self, source_id: str, refs: Sequence[ObjectRef], run_id: str) -> int:
        """Mark live objects as removed in ``run_id``; returns how many changed."""
        ...

    async def put_profiles(
        self, object_id: str, run_id: str, profiles: Sequence[ColumnProfile], at: datetime
    ) -> None:
        """Replace the object's stored profiles with these."""
        ...

    async def get_profiles(self, object_id: str) -> Sequence[StoredProfile]:
        """Ordered by column name."""
        ...

    # ---------------------------------------------------------------- artifacts

    async def save_artifact(
        self, draft: ArtifactDraft, evidence: Sequence[EvidenceItem], at: datetime
    ) -> Artifact:
        """Create version 1, return the current version if the content is unchanged, or
        create the next version. ``NotFoundError`` for an unknown source."""
        ...

    async def get_artifact(self, artifact_id: str) -> Artifact | None: ...

    async def find_artifact(self, source_id: str, kind: str, subject: str) -> Artifact | None: ...

    async def list_artifacts(
        self,
        source_id: str,
        *,
        kind: str | None = None,
        status: ArtifactStatus | None = None,
    ) -> Sequence[Artifact]:
        """Ordered by kind, then subject."""
        ...

    async def artifact_history(self, artifact_id: str) -> Sequence[ArtifactRevision]:
        """Every version, oldest first, each with its evidence."""
        ...

    async def latest_evidence(
        self, source_id: str, *, kind: str | None = None
    ) -> Mapping[str, Sequence[EvidenceItem]]:
        """The evidence of each artifact's current version, by artifact id, in one read (for
        scoring a whole source). Artifacts saved without evidence map to an empty sequence."""
        ...
