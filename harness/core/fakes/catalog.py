"""In-memory CatalogStore."""

from collections.abc import Mapping, Sequence
from datetime import datetime
from uuid import uuid4

from harness.core.errors import ConflictError, NotFoundError
from harness.core.ports.catalog import (
    Artifact,
    ArtifactDraft,
    ArtifactRevision,
    ArtifactStatus,
    CatalogObject,
    CatalogSource,
    EvidenceItem,
    IngestRun,
    RunStatus,
    StoredProfile,
    artifact_content_hash,
)
from harness.core.ports.source import ColumnProfile, ObjectRef


class InMemoryCatalogStore:
    def __init__(self) -> None:
        self._sources: dict[str, CatalogSource] = {}
        self._runs: dict[str, IngestRun] = {}
        self._objects: dict[tuple[str, str, str], CatalogObject] = {}
        self._profiles: dict[str, tuple[StoredProfile, ...]] = {}
        self._artifacts: dict[str, Artifact] = {}
        self._revisions: dict[str, list[ArtifactRevision]] = {}

    # ---------------------------------------------------------------- sources and runs

    async def upsert_source(self, source: CatalogSource) -> None:
        existing = self._sources.get(source.source_id)
        if existing is not None:
            source = source.model_copy(update={"created_at": existing.created_at})
        self._sources[source.source_id] = source

    async def get_source(self, source_id: str) -> CatalogSource | None:
        return self._sources.get(source_id)

    async def list_sources(self) -> Sequence[CatalogSource]:
        return tuple(sorted(self._sources.values(), key=lambda s: s.source_id))

    def _require_source(self, source_id: str) -> None:
        if source_id not in self._sources:
            raise NotFoundError(f"no source {source_id!r}")

    async def add_run(self, run: IngestRun) -> None:
        self._require_source(run.source_id)
        if run.run_id in self._runs:
            raise ConflictError(f"run {run.run_id!r} exists")
        self._runs[run.run_id] = run

    async def update_run(self, run: IngestRun) -> None:
        if run.run_id not in self._runs:
            raise NotFoundError(f"no run {run.run_id!r}")
        self._runs[run.run_id] = run

    async def get_run(self, run_id: str) -> IngestRun | None:
        return self._runs.get(run_id)

    async def latest_run(self, source_id: str, status: RunStatus | None = None) -> IngestRun | None:
        runs = [
            r
            for r in self._runs.values()
            if r.source_id == source_id and (status is None or r.status is status)
        ]
        return max(runs, key=lambda r: (r.started_at, r.run_id), default=None)

    # ---------------------------------------------------------------- objects and profiles

    @staticmethod
    def _key(source_id: str, ref: ObjectRef) -> tuple[str, str, str]:
        return (source_id, ref.namespace, ref.name)

    async def put_object(self, obj: CatalogObject) -> CatalogObject:
        self._require_source(obj.source_id)
        key = self._key(obj.source_id, obj.object.ref)
        existing = self._objects.get(key)
        if existing is not None:
            obj = obj.model_copy(
                update={
                    "object_id": existing.object_id,
                    "first_seen_run": existing.first_seen_run,
                }
            )
        self._objects[key] = obj
        return obj

    async def get_object(self, source_id: str, ref: ObjectRef) -> CatalogObject | None:
        return self._objects.get(self._key(source_id, ref))

    async def list_objects(
        self, source_id: str, *, include_removed: bool = False
    ) -> Sequence[CatalogObject]:
        found = [
            o
            for key, o in self._objects.items()
            if key[0] == source_id and (include_removed or o.removed_in_run is None)
        ]
        return tuple(sorted(found, key=lambda o: (o.object.ref.namespace, o.object.ref.name)))

    async def mark_removed(self, source_id: str, refs: Sequence[ObjectRef], run_id: str) -> int:
        changed = 0
        for ref in refs:
            key = self._key(source_id, ref)
            obj = self._objects.get(key)
            if obj is not None and obj.removed_in_run is None:
                self._objects[key] = obj.model_copy(update={"removed_in_run": run_id})
                changed += 1
        return changed

    async def put_profiles(
        self, object_id: str, run_id: str, profiles: Sequence[ColumnProfile], at: datetime
    ) -> None:
        if not any(o.object_id == object_id for o in self._objects.values()):
            raise NotFoundError(f"no object {object_id!r}")
        self._profiles[object_id] = tuple(
            StoredProfile(object_id=object_id, run_id=run_id, profile=p, profiled_at=at)
            for p in sorted(profiles, key=lambda p: p.column)
        )

    async def get_profiles(self, object_id: str) -> Sequence[StoredProfile]:
        return self._profiles.get(object_id, ())

    # ---------------------------------------------------------------- artifacts

    async def save_artifact(
        self, draft: ArtifactDraft, evidence: Sequence[EvidenceItem], at: datetime
    ) -> Artifact:
        self._require_source(draft.source_id)
        content_hash = artifact_content_hash(
            draft.payload, draft.status, draft.confidence, draft.impact, evidence
        )
        current = await self.find_artifact(draft.source_id, draft.kind, draft.subject)
        if current is not None and current.content_hash == content_hash:
            return current
        artifact = Artifact(
            artifact_id=current.artifact_id if current else f"a-{uuid4().hex}",
            source_id=draft.source_id,
            kind=draft.kind,
            subject=draft.subject,
            payload=draft.payload,
            status=draft.status,
            confidence=draft.confidence,
            impact=draft.impact,
            version=current.version + 1 if current else 1,
            content_hash=content_hash,
            created_at=current.created_at if current else at,
            updated_at=at,
            updated_by=draft.updated_by,
        )
        self._artifacts[artifact.artifact_id] = artifact
        self._revisions.setdefault(artifact.artifact_id, []).append(
            ArtifactRevision(
                artifact_id=artifact.artifact_id,
                version=artifact.version,
                payload=artifact.payload,
                status=artifact.status,
                confidence=artifact.confidence,
                impact=artifact.impact,
                content_hash=content_hash,
                changed_at=at,
                changed_by=draft.updated_by,
                reason=draft.reason,
                evidence=tuple(evidence),
            )
        )
        return artifact

    async def get_artifact(self, artifact_id: str) -> Artifact | None:
        return self._artifacts.get(artifact_id)

    async def find_artifact(self, source_id: str, kind: str, subject: str) -> Artifact | None:
        return next(
            (
                a
                for a in self._artifacts.values()
                if (a.source_id, a.kind, a.subject) == (source_id, kind, subject)
            ),
            None,
        )

    async def list_artifacts(
        self,
        source_id: str,
        *,
        kind: str | None = None,
        status: ArtifactStatus | None = None,
    ) -> Sequence[Artifact]:
        found = [
            a
            for a in self._artifacts.values()
            if a.source_id == source_id
            and (kind is None or a.kind == kind)
            and (status is None or a.status is status)
        ]
        return tuple(sorted(found, key=lambda a: (a.kind, a.subject)))

    async def artifact_history(self, artifact_id: str) -> Sequence[ArtifactRevision]:
        return tuple(self._revisions.get(artifact_id, ()))

    async def latest_evidence(
        self, source_id: str, *, kind: str | None = None
    ) -> Mapping[str, Sequence[EvidenceItem]]:
        return {
            a.artifact_id: self._revisions[a.artifact_id][-1].evidence
            for a in self._artifacts.values()
            if a.source_id == source_id and (kind is None or a.kind == kind)
        }
