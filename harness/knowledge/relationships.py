"""Relationship inference: which column joins to which, with the evidence for it.

Candidates come from four kinds of evidence, each with a score in 0..1:

- ``declared_fk``: the source declares the foreign key (Postgres does, ClickHouse can't).
- ``name_match`` / ``entity_name`` / ``name_suffix``: the child column is named like another
  object's identity column (``orders.store_id`` -> ``stores.store_id``), like ``<entity>_id``
  for an object called ``<entities>`` (``orders.customer_id`` -> ``customers.id``), or ends
  with it (``categories.parent_category_id`` -> ``categories.category_id``).
- ``query_log_join``: people join the two columns in queries the source logged.

Name rules need matching type families. Scores combine as a noisy-OR. Data then confirms or
demotes: ``value_overlap`` is the share of sampled distinct child values found in the parent.
High overlap raises confidence; overlap below ``min_overlap`` scales it down, so two columns
that merely share a name don't join. Direction is child -> parent, the parent being the
object's identity column (its sole primary key, or a unique ``<entity>_id``/``id`` column).
"""

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from pydantic import JsonValue

from harness.core import (
    AccessDeniedError,
    Artifact,
    ArtifactDraft,
    ArtifactStatus,
    CatalogObject,
    ColumnProfile,
    EvidenceItem,
    ObjectRef,
    QueryFailedError,
    SourceObject,
    ValueOverlap,
)
from harness.knowledge.grouping import CONFIDENCE_CAP, is_stale, stale_payload, type_family
from harness.knowledge.ingest import StageContext
from harness.knowledge.joins import ColumnRef, ObservedJoins, observed_joins
from harness.knowledge.naming import has_boundaries, match_key

ARTIFACT_KIND = "relationship"
UPDATED_BY = "rules:relationships"

SCORES = {
    "declared_fk": 0.95,
    "name_match": 0.6,
    "entity_name": 0.55,
    "name_suffix": 0.5,
}
OVERLAP_WEIGHT = 0.5
"""How much full value overlap adds on its own: confirmation, not proof (any two integer
columns overlap somewhat)."""
QUERY_LOG_CAP = 0.9
UNIQUE_TOLERANCE = 0.98
"""A profiled column counts as unique when its distinct estimate covers this share of the
non-null sampled rows (sketch-based distinct counts are approximate)."""

_IDENTIFIER = re.compile(r"(^|_)(id|key|code)$|[a-z]Id$")
GLUED_KEY_ENDINGS = ("id", "key", "code")
"""Glued names end in their key word too (``fccode``, ``vehicleid``); only a name that matches
a real key somewhere becomes a candidate, so ``paid`` or ``valid`` find nothing."""
_COPY = re.compile(r"_(temp|tmp|test|bak|backup|old|local|copy|\d+|v\d+)$")
"""Names of working copies (``sz_trip_temp``, ``sz_fc_master_01``): never a key's owner when
the original is also there."""


def owner_of(parents: Sequence[ObjectRef]) -> ObjectRef | None:
    """The one object that owns a key name: the only one, or the only non-copy."""
    if len(parents) == 1:
        return parents[0]
    originals = [p for p in parents if not _COPY.search(p.name)]
    return originals[0] if len(originals) == 1 else None


def singular(name: str) -> str:
    if name.endswith("ies") and len(name) > 3:
        return name[:-3] + "y"
    if name.endswith(("sses", "xes", "ches", "shes")):
        return name[:-2]
    if name.endswith("s") and not name.endswith(("ss", "us", "is")):
        return name[:-1]
    return name


def noisy_or(scores: Iterable[float]) -> float:
    return 1.0 - math.prod(1.0 - min(1.0, max(0.0, s)) for s in scores)


def query_log_score(statements: int) -> float:
    """0.5 for one statement, approaching ``QUERY_LOG_CAP`` as more statements join."""
    return min(QUERY_LOG_CAP, 1.0 - 0.5**statements)


@dataclass(frozen=True)
class Signal:
    rule: str
    score: float
    detail: str


@dataclass
class Candidate:
    child: ColumnRef
    parent: ColumnRef
    signals: list[Signal] = field(default_factory=list)

    @property
    def subject(self) -> str:
        return f"{self.child}->{self.parent}"

    def add(self, signal: Signal) -> None:
        if all(s.rule != signal.rule for s in self.signals):
            self.signals.append(signal)


@dataclass(frozen=True)
class Scored:
    confidence: float
    overlap: Signal | None
    demoted: bool


class Schema:
    """What inference knows about a source: objects, column types and profiles."""

    def __init__(
        self,
        objects: Sequence[SourceObject],
        profiles: Mapping[ObjectRef, Mapping[str, ColumnProfile]],
    ) -> None:
        self.objects = {o.ref: o for o in objects}
        self.profiles = profiles
        self.identity = {ref: col for ref, o in self.objects.items() if (col := self._identity(o))}

    def family(self, ref: ObjectRef, column: str) -> str | None:
        obj = self.objects.get(ref)
        if obj is None:
            return None
        for info in obj.columns:
            if info.name == column:
                return type_family(info.native_type).value
        return None

    def unique(self, ref: ObjectRef, column: str) -> bool | None:
        """Unique per the profile, or None when there is no usable profile."""
        profile = self.profiles.get(ref, {}).get(column)
        if profile is None or profile.sampled_rows == 0:
            return None
        non_null = profile.sampled_rows * (1.0 - profile.null_fraction)
        if non_null == 0:
            return None
        return (
            profile.null_fraction == 0 and profile.distinct_estimate >= UNIQUE_TOLERANCE * non_null
        )

    def _identity(self, obj: SourceObject) -> str | None:
        names = {c.name for c in obj.columns}
        entity = singular(obj.ref.name)
        for name in (f"{entity}_id", f"{obj.ref.name}_id", "id"):
            if name not in names:
                continue
            unique = self.unique(obj.ref, name)
            # unique per the profile, or unprofiled and not contradicted by the primary key
            if unique or (unique is None and obj.primary_key in ((), (name,))):
                return name
        if len(obj.primary_key) == 1 and self.unique(obj.ref, obj.primary_key[0]) is not False:
            return obj.primary_key[0]
        return None

    def compatible(self, a: ColumnRef, b: ColumnRef) -> bool:
        fa, fb = self.family(a.object, a.column), self.family(b.object, b.column)
        return fa is not None and fa == fb and fa not in {"bool", "other"}


def _is_identifier(column: str) -> bool:
    """Named like a key in any style: ``fc_code``, ``fcCode``, and glued ``fccode``."""
    return bool(_IDENTIFIER.search(column)) or match_key(column).endswith(GLUED_KEY_ENDINGS)


def _name_candidates(schema: Schema) -> Iterable[tuple[ColumnRef, ColumnRef, Signal]]:
    """Joins suggested by names, compared by ``match_key`` so naming styles don't matter:
    ``sz_ordersraw.fccode`` finds ``sz_fc_master.fc_code`` like ``sz_trip.fc_code`` does."""
    by_identity: dict[str, list[ObjectRef]] = {}
    by_entity: dict[str, list[ObjectRef]] = {}
    for ref, column in schema.identity.items():
        by_identity.setdefault(match_key(column), []).append(ref)
        by_entity.setdefault(match_key(singular(ref.name)), []).append(ref)
    owners = {key: owner_of(parents) for key, parents in by_identity.items()}
    for ref, obj in schema.objects.items():
        for info in obj.columns:
            column = info.name
            if not _is_identifier(column):
                continue
            key = match_key(column)
            child = ColumnRef(ref.namespace, ref.name, column)
            if key in by_identity:
                parent = owners[key]
                if parent is None or parent == ref:
                    continue  # several owners (leave it to other evidence), or the key itself
                parent_column = schema.identity[parent]
                copies = len(by_identity[key]) - 1
                spelled = "" if parent_column == column else f" (spelled {parent_column} there)"
                yield (
                    child,
                    ColumnRef(parent.namespace, parent.name, parent_column),
                    Signal(
                        "name_match",
                        SCORES["name_match"],
                        f"{column} is {parent.name}'s key{spelled}"
                        + (f" (preferred over {copies} working copies)" if copies else ""),
                    ),
                )
                continue
            entity = key.removesuffix("id") if key.endswith("id") and len(key) > 2 else None
            entities = by_entity.get(entity, []) if entity else []
            if len(entities) == 1 and entities[0] != ref:
                (parent,) = entities
                yield (
                    child,
                    ColumnRef(parent.namespace, parent.name, schema.identity[parent]),
                    Signal(
                        "entity_name",
                        SCORES["entity_name"],
                        f"{column} names the entity {parent.name}",
                    ),
                )
                continue
            suffixes = [
                (owner_key, parent)
                for owner_key, parent in owners.items()
                if parent is not None
                and has_boundaries(schema.identity[parent])  # a multi-word key: fc_code
                and key.endswith(owner_key)
                and key != owner_key
            ]
            if not suffixes:
                continue
            longest = max(len(k) for k, _ in suffixes)
            best = [(k, p) for k, p in suffixes if len(k) == longest]
            if len(best) == 1:
                _, parent = best[0]
                parent_column = schema.identity[parent]
                yield (
                    child,
                    ColumnRef(parent.namespace, parent.name, parent_column),
                    Signal(
                        "name_suffix",
                        SCORES["name_suffix"],
                        f"{column} ends with {parent.name}'s key {parent_column}",
                    ),
                )


def _orient(schema: Schema, a: ColumnRef, b: ColumnRef) -> tuple[ColumnRef, ColumnRef] | None:
    """(child, parent) for an observed join, or None when the direction is unclear."""

    def is_identity(c: ColumnRef) -> bool:
        return schema.identity.get(c.object) == c.column

    if is_identity(a) != is_identity(b):
        return (b, a) if is_identity(a) else (a, b)
    if is_identity(a):
        return None  # identity to identity (1:1): no way to tell which side owns the other
    ua, ub = schema.unique(a.object, a.column), schema.unique(b.object, b.column)
    if bool(ua) != bool(ub):
        return (b, a) if ua else (a, b)
    return None


def infer_candidates(
    schema: Schema, joins: ObservedJoins | None = None
) -> tuple[dict[str, Candidate], int]:
    """Every candidate relationship with its non-data evidence, keyed by subject, and the
    number of observed joins whose direction couldn't be decided."""
    found: dict[str, Candidate] = {}

    def candidate(child: ColumnRef, parent: ColumnRef) -> Candidate:
        c = Candidate(child, parent)
        return found.setdefault(c.subject, c)

    for ref, obj in schema.objects.items():
        for fk in obj.foreign_keys:
            if len(fk.columns) != 1 or fk.references not in schema.objects:
                continue  # composite keys: not modelled as a single-column join (yet)
            child = ColumnRef(ref.namespace, ref.name, fk.columns[0])
            parent = ColumnRef(
                fk.references.namespace, fk.references.name, fk.referenced_columns[0]
            )
            candidate(child, parent).add(
                Signal("declared_fk", SCORES["declared_fk"], "the source declares this key")
            )
    for child, parent, signal in _name_candidates(schema):
        if schema.compatible(child, parent):
            candidate(child, parent).add(signal)
    ambiguous = 0
    if joins is not None:
        for pair, count in sorted(joins.pairs.items(), key=lambda kv: sorted(kv[0])):
            a, b = sorted(pair)
            oriented = _orient(schema, a, b)
            if oriented is None or not schema.compatible(a, b):
                ambiguous += 1
                continue
            child, parent = oriented
            candidate(child, parent).add(
                Signal(
                    "query_log_join",
                    query_log_score(count),
                    f"joined in {count} logged statement{'s' if count != 1 else ''}",
                )
            )
    return found, ambiguous


def overlap_signal(overlap: ValueOverlap) -> Signal | None:
    if overlap.child_distinct == 0:
        return None
    return Signal(
        "value_overlap",
        round(overlap.ratio, 4),
        f"{overlap.matched} of {overlap.child_distinct} sampled distinct values are in the parent",
    )


def score(signals: Sequence[Signal], overlap: Signal | None, *, min_overlap: float) -> Scored:
    confidence = noisy_or(s.score for s in signals)
    if overlap is None:
        return Scored(_capped(confidence), None, demoted=False)
    if overlap.score < min_overlap:
        return Scored(_capped(confidence * overlap.score), overlap, demoted=True)
    return Scored(_capped(noisy_or([confidence, OVERLAP_WEIGHT * overlap.score])), overlap, False)


def _capped(confidence: float) -> float:
    return round(min(CONFIDENCE_CAP, confidence), 4)


def cardinality(schema: Schema, child: ColumnRef) -> str:
    return "one_to_one" if schema.unique(child.object, child.column) else "many_to_one"


class RelationshipStage:
    """Source-level stage: infers relationships across all objects after the per-object
    stages ran. Value overlap is measured again only for pairs touching a changed object
    (every pair on ``force``); unchanged pairs reuse their recorded overlap evidence."""

    name = "relationships"
    every_run = False

    def __init__(
        self,
        *,
        overlap_sample_rows: int,
        min_overlap: float,
        min_confidence: float,
        query_log_lookback: timedelta,
        query_log_limit: int,
    ) -> None:
        self._sample_rows = overlap_sample_rows
        self._min_overlap = min_overlap
        self._min_confidence = min_confidence
        self._lookback = query_log_lookback
        self._log_limit = query_log_limit

    async def _joins(self, context: StageContext, schema: Schema) -> ObservedJoins | None:
        try:
            entries = await context.adapter.read_query_log(
                context.clock.now() - self._lookback, self._log_limit
            )
        except AccessDeniedError, QueryFailedError:
            context.count("query_log_unavailable")
            return None
        joins = observed_joins(
            (e.statement for e in entries),
            engine=context.adapter.engine,
            columns={ref: [c.name for c in o.columns] for ref, o in schema.objects.items()},
        )
        context.count("query_log_statements", joins.statements)
        context.count("query_log_unparsed", joins.unparsed)
        return joins

    async def run(
        self,
        context: StageContext,
        objects: Sequence[CatalogObject],
        changed: frozenset[ObjectRef] | None,
    ) -> None:
        profiles = {
            o.object.ref: {
                p.profile.column: p.profile for p in await context.catalog.get_profiles(o.object_id)
            }
            for o in objects
        }
        schema = Schema([o.object for o in objects], profiles)
        candidates, ambiguous = infer_candidates(schema, await self._joins(context, schema))
        context.count("joins_ambiguous", ambiguous)
        existing = {
            a.subject: a
            for a in await context.catalog.list_artifacts(context.source_id, kind=ARTIFACT_KIND)
        }
        now = context.clock.now()
        for subject, cand in sorted(candidates.items()):
            current = existing.pop(subject, None)
            overlap, overlap_item = await self._overlap(context, cand, current, changed, now)
            scored = score(cand.signals, overlap, min_overlap=self._min_overlap)
            if scored.confidence < self._min_confidence:
                context.count("relationships_rejected")
                if current is not None:
                    existing[subject] = current  # hidden below
                continue
            payload: dict[str, JsonValue] = {
                "from": {
                    "object": f"{cand.child.namespace}.{cand.child.name}",
                    "column": cand.child.column,
                },
                "to": {
                    "object": f"{cand.parent.namespace}.{cand.parent.name}",
                    "column": cand.parent.column,
                },
                "cardinality": cardinality(schema, cand.child),
                "join": f"{cand.child} = {cand.parent}",
            }
            keep_status = current is not None and current.payload == payload
            evidence = [_item(s, context, now) for s in cand.signals]
            if overlap_item is not None:
                evidence.append(overlap_item)
            await context.catalog.save_artifact(
                ArtifactDraft(
                    source_id=context.source_id,
                    kind=ARTIFACT_KIND,
                    subject=subject,
                    payload=payload,
                    status=current.status if keep_status and current else ArtifactStatus.PROPOSED,
                    confidence=scored.confidence,
                    impact=current.impact if current else None,  # scoring owns impact
                    updated_by=UPDATED_BY,
                    reason=f"evidence: {', '.join(s.rule for s in cand.signals)}"
                    + (", value_overlap" if overlap else ""),
                ),
                evidence,
                now,
            )
            context.count("relationships")
        for subject, stale in sorted(existing.items()):
            if is_stale(stale):
                continue
            history = await context.catalog.artifact_history(stale.artifact_id)
            await context.catalog.save_artifact(
                ArtifactDraft(
                    source_id=context.source_id,
                    kind=ARTIFACT_KIND,
                    subject=subject,
                    payload=stale_payload(stale.payload),
                    status=ArtifactStatus.HIDDEN,
                    confidence=stale.confidence,
                    impact=stale.impact,
                    updated_by=UPDATED_BY,
                    reason="the evidence no longer supports this relationship, or a column is gone",
                ),
                history[-1].evidence if history else [],
                now,
            )
            context.count("relationships_hidden")

    async def _overlap(
        self,
        context: StageContext,
        cand: Candidate,
        current: Artifact | None,
        changed: frozenset[ObjectRef] | None,
        now: datetime,
    ) -> tuple[Signal | None, EvidenceItem | None]:
        """Overlap for a candidate: the recorded evidence when neither side changed (kept as
        observed then), otherwise measured now."""
        touched = changed is None or cand.child.object in changed or cand.parent.object in changed
        if not touched and current is not None:
            history = await context.catalog.artifact_history(current.artifact_id)
            recorded = next(
                (e for e in (history[-1].evidence if history else []) if e.kind == "value_overlap"),
                None,
            )
            if recorded is not None:
                detail = str(recorded.details.get("detail", ""))
                return Signal("value_overlap", recorded.score, detail), recorded
        try:
            measured = await context.adapter.value_overlap(
                cand.child.object,
                cand.child.column,
                cand.parent.object,
                cand.parent.column,
                self._sample_rows,
            )
        except QueryFailedError:
            context.count("overlap_failed")
            return None, None
        context.count("overlap_checks")
        signal = overlap_signal(measured)
        return signal, (_item(signal, context, now) if signal else None)


def _item(signal: Signal, context: StageContext, now: datetime) -> EvidenceItem:
    return EvidenceItem(
        kind=signal.rule,
        score=min(1.0, signal.score),
        details={"detail": signal.detail},
        observed_at=now,
        run_id=context.run_id,
    )
