"""Read views of a source's catalog for people: objects, their columns with profiles, the
column groups and descriptions ingestion proposed, and the relationships inferred.

Hidden artifacts (a column that stopped matching, a relationship that lost its evidence)
are left out: they are history, not the current catalog.
"""

from collections.abc import Iterable, Sequence

from pydantic import AwareDatetime, NonNegativeInt

from harness.core import (
    Artifact,
    ArtifactStatus,
    CatalogStore,
    ColumnProfile,
    CoreModel,
    NotFoundError,
    ObjectKind,
    ObjectRef,
)
from harness.knowledge.enrichment import DESCRIPTION_KIND
from harness.knowledge.grouping import ARTIFACT_KIND as GROUP_KIND
from harness.knowledge.grouping import NUMERIC_TEXT_KIND
from harness.knowledge.relationships import ARTIFACT_KIND as RELATIONSHIP_KIND


class SourceNotInCatalogError(NotFoundError):
    """The source has never been registered, so it has no catalog to browse."""


class ObjectNotFoundError(NotFoundError):
    """No such object in the source's catalog."""


class ArtifactBrief(CoreModel):
    status: ArtifactStatus
    confidence: float | None
    updated_by: str
    version: int


class GroupView(ArtifactBrief):
    group: str


class DescriptionView(ArtifactBrief):
    text: str


class ColumnView(CoreModel):
    name: str
    native_type: str
    nullable: bool
    comment: str
    in_primary_key: bool
    in_sort_key: bool
    profile: ColumnProfile | None
    group: GroupView | None
    description: DescriptionView | None
    numbers_as_text: bool = False
    """Its text values are all numbers and no reviewer has said that is intended."""


class EvidenceBrief(CoreModel):
    kind: str
    score: float
    detail: str


class RelationshipView(CoreModel):
    subject: str
    from_object: str
    from_column: str
    to_object: str
    to_column: str
    cardinality: str
    join: str
    status: ArtifactStatus
    confidence: float | None
    evidence: tuple[EvidenceBrief, ...]


class ObjectSummary(CoreModel):
    object_id: str
    namespace: str
    name: str
    kind: ObjectKind
    columns: NonNegativeInt
    grouped_columns: NonNegativeInt
    described_columns: NonNegativeInt
    estimated_rows: NonNegativeInt | None
    description: str | None
    removed: bool
    last_seen_run: str


class ObjectDetail(ObjectSummary):
    comment: str
    primary_key: tuple[str, ...]
    sort_key: tuple[str, ...]
    partition_key: tuple[str, ...]
    profiled_at: AwareDatetime | None
    first_seen_run: str
    column_views: tuple[ColumnView, ...]
    outgoing: tuple[RelationshipView, ...]
    """Joins from this object's columns to another object's key."""
    incoming: tuple[RelationshipView, ...]
    """Joins from other objects to this object's key."""


def _label(ref: ObjectRef) -> str:
    return f"{ref.namespace}.{ref.name}"


def _group(artifact: Artifact) -> GroupView:
    return GroupView(
        group=str(artifact.payload["group"]),
        status=artifact.status,
        confidence=artifact.confidence,
        updated_by=artifact.updated_by,
        version=artifact.version,
    )


def _description(artifact: Artifact) -> DescriptionView:
    return DescriptionView(
        text=str(artifact.payload["text"]),
        status=artifact.status,
        confidence=artifact.confidence,
        updated_by=artifact.updated_by,
        version=artifact.version,
    )


def _visible(artifacts: Iterable[Artifact]) -> dict[str, Artifact]:
    return {a.subject: a for a in artifacts if a.status is not ArtifactStatus.HIDDEN}


class CatalogBrowser:
    def __init__(self, catalog: CatalogStore) -> None:
        self._catalog = catalog

    async def _require(self, source_id: str) -> None:
        if await self._catalog.get_source(source_id) is None:
            raise SourceNotInCatalogError(f"source {source_id!r} is not registered")

    async def _artifacts(self, source_id: str, kind: str) -> dict[str, Artifact]:
        return _visible(await self._catalog.list_artifacts(source_id, kind=kind))

    async def objects(
        self, source_id: str, *, include_removed: bool = False
    ) -> list[ObjectSummary]:
        await self._require(source_id)
        groups = await self._artifacts(source_id, GROUP_KIND)
        descriptions = await self._artifacts(source_id, DESCRIPTION_KIND)
        found = await self._catalog.list_objects(source_id, include_removed=include_removed)
        summaries = []
        for obj in found:
            label = _label(obj.object.ref)
            names = [c.name for c in obj.object.columns]
            described = descriptions.get(label)
            summaries.append(
                ObjectSummary(
                    object_id=obj.object_id,
                    namespace=obj.object.ref.namespace,
                    name=obj.object.ref.name,
                    kind=obj.object.kind,
                    columns=len(names),
                    grouped_columns=sum(f"{label}.{n}" in groups for n in names),
                    described_columns=sum(f"{label}.{n}" in descriptions for n in names),
                    estimated_rows=obj.object.estimated_rows,
                    description=_text(described),
                    removed=obj.removed_in_run is not None,
                    last_seen_run=obj.last_seen_run,
                )
            )
        return sorted(summaries, key=lambda s: (s.namespace, s.name))

    async def relationships(self, source_id: str) -> list[RelationshipView]:
        await self._require(source_id)
        found = await self._artifacts(source_id, RELATIONSHIP_KIND)
        return [
            await self._relationship(a) for a in sorted(found.values(), key=lambda a: a.subject)
        ]

    async def object(self, source_id: str, namespace: str, name: str) -> ObjectDetail:
        await self._require(source_id)
        ref = ObjectRef(namespace=namespace, name=name)
        obj = await self._catalog.get_object(source_id, ref)
        if obj is None:
            raise ObjectNotFoundError(f"no object {namespace}.{name} in source {source_id!r}")
        label = _label(ref)
        stored = await self._catalog.get_profiles(obj.object_id)
        profiles = {p.profile.column: p.profile for p in stored}
        groups = await self._artifacts(source_id, GROUP_KIND)
        descriptions = await self._artifacts(source_id, DESCRIPTION_KIND)
        numeric_text = {
            subject
            for subject, a in (await self._artifacts(source_id, NUMERIC_TEXT_KIND)).items()
            if a.status is not ArtifactStatus.REJECTED
        }
        columns = []
        for info in obj.object.columns:
            subject = f"{label}.{info.name}"
            group = groups.get(subject)
            described = descriptions.get(subject)
            columns.append(
                ColumnView(
                    name=info.name,
                    native_type=info.native_type,
                    nullable=info.nullable,
                    comment=info.comment,
                    in_primary_key=info.name in obj.object.primary_key,
                    in_sort_key=info.name in obj.object.sort_key,
                    profile=profiles.get(info.name),
                    group=_group(group) if group else None,
                    description=_description(described) if described else None,
                    numbers_as_text=subject in numeric_text,
                )
            )
        relationships = await self._artifacts(source_id, RELATIONSHIP_KIND)
        outgoing = [a for a in relationships.values() if _side(a, "from") == label]
        incoming = [a for a in relationships.values() if _side(a, "to") == label]
        names = [c.name for c in obj.object.columns]
        return ObjectDetail(
            object_id=obj.object_id,
            namespace=namespace,
            name=name,
            kind=obj.object.kind,
            columns=len(names),
            grouped_columns=sum(c.group is not None for c in columns),
            described_columns=sum(c.description is not None for c in columns),
            estimated_rows=obj.object.estimated_rows,
            description=_text(descriptions.get(label)),
            removed=obj.removed_in_run is not None,
            last_seen_run=obj.last_seen_run,
            comment=obj.object.comment,
            primary_key=obj.object.primary_key,
            sort_key=obj.object.sort_key,
            partition_key=obj.object.partition_key,
            profiled_at=max((p.profiled_at for p in stored), default=None),
            first_seen_run=obj.first_seen_run,
            column_views=tuple(columns),
            outgoing=tuple([await self._relationship(a) for a in _ordered(outgoing)]),
            incoming=tuple([await self._relationship(a) for a in _ordered(incoming)]),
        )

    async def _relationship(self, artifact: Artifact) -> RelationshipView:
        history = await self._catalog.artifact_history(artifact.artifact_id)
        evidence = history[-1].evidence if history else ()
        payload = artifact.payload
        source, target = payload["from"], payload["to"]
        if not isinstance(source, dict) or not isinstance(target, dict):
            raise TypeError(f"relationship {artifact.subject!r} has no from/to objects")
        return RelationshipView(
            subject=artifact.subject,
            from_object=str(source["object"]),
            from_column=str(source["column"]),
            to_object=str(target["object"]),
            to_column=str(target["column"]),
            cardinality=str(payload.get("cardinality", "")),
            join=str(payload.get("join", "")),
            status=artifact.status,
            confidence=artifact.confidence,
            evidence=tuple(
                EvidenceBrief(kind=e.kind, score=e.score, detail=str(e.details.get("detail", "")))
                for e in evidence
            ),
        )


def _text(artifact: Artifact | None) -> str | None:
    if artifact is None:
        return None
    text = str(artifact.payload.get("text", "")).strip()
    return text or None


def _side(artifact: Artifact, side: str) -> str | None:
    value = artifact.payload.get(side)
    return str(value["object"]) if isinstance(value, dict) else None


def _ordered(artifacts: Sequence[Artifact]) -> list[Artifact]:
    return sorted(artifacts, key=lambda a: a.subject)
