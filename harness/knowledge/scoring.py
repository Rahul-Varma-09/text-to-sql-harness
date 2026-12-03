"""Confidence from evidence and impact from the dependency graph (P2.1), and the trust tier they
put an artifact in (P2.2): auto-accepted, provisional, review or hidden.

**Confidence** is recomputed from an artifact's current evidence, the same way for every run
and every source, so it changes only when the evidence (or this model) does:

- *Supporting* evidence combines per artifact kind. Column-group rule signals **add up**
  (each rule contributes part of the case: the name, the type, the key). Relationship and
  description evidence is independent, so it combines as a **noisy-OR**
  (``1 - prod(1 - score)``). A kind's weight scales how far its scores are trusted.
- *Gating* evidence checks the claim against the data. Value overlap under its threshold
  multiplies confidence by the overlap (a shared name over disjoint values is not a join);
  at or above it, the overlap counts as supporting evidence at its weight.
- Confidence is capped below 1: only a person makes something certain.

**Impact** estimates how far a mistake would reach, from the joins inferred between objects:

- a join: how many joins share its parent key (a wrong master key breaks all of them), plus
  the objects upstream of its child (they reach the parent through it);
- a group or description of a join column: 1 + the joins on that key + the objects upstream
  of its object; of any other column: 1;
- an object's description: 1 + the objects upstream of it.

"Upstream of X" is every object with a chain of joins to X. Hidden and rejected joins don't
count. In the bronze/silver warehouse, ``fc_code`` joins to ``silver.sz_fc_master`` reach
past ``INGEST_IMPACT_CUT``; a leaf table's columns stay at 1.
"""

import hashlib
import json
from collections import defaultdict, deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from pydantic import JsonValue

from harness.core import (
    Artifact,
    ArtifactDraft,
    ArtifactStatus,
    CatalogObject,
    EvidenceItem,
    ObjectRef,
)
from harness.knowledge.enrichment import (
    DESCRIPTION_CONFIDENCE,
    DESCRIPTION_KIND,
    GROUP_CONFIDENCE,
    LLM_EVIDENCE,
)
from harness.knowledge.grouping import ARTIFACT_KIND as GROUP_KIND
from harness.knowledge.grouping import CONFIDENCE_CAP, is_stale
from harness.knowledge.ingest import StageContext
from harness.knowledge.relationships import ARTIFACT_KIND as RELATIONSHIP_KIND
from harness.knowledge.relationships import OVERLAP_WEIGHT
from harness.knowledge.review import last_decision

CAP = CONFIDENCE_CAP
"""The most confidence evidence alone can earn; certainty is a person's call."""


class Combine(StrEnum):
    SUM = "sum"
    NOISY_OR = "noisy_or"


@dataclass(frozen=True)
class Gate:
    below: float
    """Under this score the evidence counts against the claim (confidence times score)."""
    weight: float
    """At or above it, the evidence supports the claim at this weight."""


def _noisy_or(scores: Sequence[float]) -> float:
    remaining = 1.0
    for score in scores:
        remaining *= 1.0 - min(1.0, max(0.0, score))
    return 1.0 - remaining


@dataclass(frozen=True)
class ConfidenceModel:
    combine: Mapping[str, Combine]
    """How supporting evidence adds up, per artifact kind (default: noisy-OR)."""
    gates: Mapping[str, Gate] = field(default_factory=dict)
    """Evidence kinds that check a claim against the data."""
    weights: Mapping[str, float] = field(default_factory=dict)
    """Trust in each supporting evidence kind's scores (default 1.0)."""
    assigned: Mapping[tuple[str, str], float] = field(default_factory=dict)
    """(artifact kind, evidence kind) -> the score that evidence counts for, whatever score it
    was stored with. For evidence whose score is a setting rather than a measurement (an LLM
    proposal): changing the setting rescores what was written before, not only what comes next."""
    cap: float = CAP

    @classmethod
    def default(cls, *, min_overlap: float) -> ConfidenceModel:
        """The model ingestion's stages already apply when they propose an artifact."""
        return cls(
            combine={
                GROUP_KIND: Combine.SUM,
                RELATIONSHIP_KIND: Combine.NOISY_OR,
                DESCRIPTION_KIND: Combine.NOISY_OR,
            },
            gates={"value_overlap": Gate(below=min_overlap, weight=OVERLAP_WEIGHT)},
            assigned={
                (DESCRIPTION_KIND, LLM_EVIDENCE): DESCRIPTION_CONFIDENCE,
                (GROUP_KIND, LLM_EVIDENCE): GROUP_CONFIDENCE,
            },
        )

    def confidence(self, kind: str, evidence: Sequence[EvidenceItem]) -> float | None:
        """None when there is no evidence to score (the artifact keeps what it has)."""
        if not evidence:
            return None
        support = [
            self.weights.get(e.kind, 1.0) * self.assigned.get((kind, e.kind), e.score)
            for e in evidence
            if e.kind not in self.gates
        ]
        if self.combine.get(kind, Combine.NOISY_OR) is Combine.SUM:
            value = min(self.cap, sum(support))
        else:
            value = _noisy_or(support)
        for item in evidence:
            gate = self.gates.get(item.kind)
            if gate is None:
                continue
            if item.score < gate.below:
                value *= item.score
            else:
                value = _noisy_or([value, gate.weight * item.score])
        return round(min(self.cap, value), 4)


# ------------------------------------------------------------------ impact


def _label(ref: ObjectRef) -> str:
    return f"{ref.namespace}.{ref.name}"


def _target(artifact: Artifact) -> tuple[str, str | None] | None:
    """(object, column or None) a column group or description is about."""
    payload = artifact.payload
    obj = payload.get("object")
    column = payload.get("column")
    if isinstance(obj, str):
        return obj, column if isinstance(column, str) else None
    parts = artifact.subject.split(".")
    if len(parts) < 2:
        return None
    return ".".join(parts[:2]), ".".join(parts[2:]) or None


def _endpoint(value: object) -> tuple[str, str] | None:
    if isinstance(value, dict):
        obj, column = value.get("object"), value.get("column")
        if isinstance(obj, str) and isinstance(column, str):
            return obj, column
    return None


def impacts(artifacts: Sequence[Artifact]) -> dict[str, float]:
    """Impact of every relationship, column group and description, by artifact id."""
    joins: list[tuple[Artifact, tuple[str, str], tuple[str, str]]] = []
    for a in artifacts:
        if a.kind != RELATIONSHIP_KIND or a.status in {
            ArtifactStatus.HIDDEN,
            ArtifactStatus.REJECTED,
        }:
            continue
        child, parent = _endpoint(a.payload.get("from")), _endpoint(a.payload.get("to"))
        if child and parent:
            joins.append((a, child, parent))
    fan_in: dict[tuple[str, str], int] = defaultdict(int)
    join_columns: set[tuple[str, str]] = set()
    pointing_at: dict[str, set[str]] = defaultdict(set)
    for _, child, parent in joins:
        fan_in[parent] += 1
        join_columns.update((child, parent))
        pointing_at[parent[0]].add(child[0])

    cache: dict[str, int] = {}

    def upstream(obj: str) -> int:
        if obj not in cache:
            seen: set[str] = set()
            queue = deque(pointing_at.get(obj, ()))
            while queue:
                node = queue.popleft()
                if node in seen or node == obj:
                    continue
                seen.add(node)
                queue.extend(pointing_at.get(node, ()))
            cache[obj] = len(seen)
        return cache[obj]

    found: dict[str, float] = {}
    for artifact, child, parent in joins:
        found[artifact.artifact_id] = float(fan_in[parent] + upstream(child[0]))
    for artifact in artifacts:
        if artifact.kind not in {GROUP_KIND, DESCRIPTION_KIND} or artifact.artifact_id in found:
            continue
        target = _target(artifact)
        if target is None:
            continue
        obj, column = target
        if column is None:
            found[artifact.artifact_id] = float(1 + upstream(obj))
        elif (obj, column) in join_columns:
            found[artifact.artifact_id] = float(1 + fan_in.get((obj, column), 0) + upstream(obj))
        else:
            found[artifact.artifact_id] = 1.0
    return found


# ------------------------------------------------------------------ tiers


@dataclass(frozen=True)
class TierPolicy:
    """Where confidence and impact put an artifact (thresholds from settings):

    ==================  ===================  =====================
    confidence          impact < cut         impact >= cut
    ==================  ===================  =====================
    >= conf_high        auto_accepted        review
    >= conf_low         provisional          review
    < conf_low          hidden               review
    ==================  ===================  =====================

    Auto-accepted and provisional artifacts are used (provisional ones flagged); hidden ones
    are kept but not used; review ones wait for a person. No score means review.
    """

    conf_high: float
    conf_low: float
    impact_cut: float
    spotcheck_rate: float = 0.0
    """Share of would-be auto-accepted artifacts sent to review as spot checks (P2.4)."""

    def sampled(self, artifact_id: str, payload: Mapping[str, JsonValue]) -> bool:
        """Whether this artifact, as it stands, is spot-checked. The draw is a hash of the
        artifact and its content: the same every run (no churn), fresh when the content
        changes, uniform over [0, 1) so ``spotcheck_rate`` of artifacts are drawn."""
        if self.spotcheck_rate <= 0.0:
            return False
        content = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
        digest = hashlib.sha256(f"{artifact_id}\n{content}".encode()).digest()
        return int.from_bytes(digest[:8]) / 2**64 < self.spotcheck_rate

    def tier(self, confidence: float | None, impact: float | None) -> ArtifactStatus:
        if confidence is None or (impact is not None and impact >= self.impact_cut):
            return ArtifactStatus.REVIEW
        if confidence >= self.conf_high:
            return ArtifactStatus.AUTO_ACCEPTED
        if confidence >= self.conf_low:
            return ArtifactStatus.PROVISIONAL
        return ArtifactStatus.HIDDEN

    def explain(
        self, status: ArtifactStatus, confidence: float | None, impact: float | None
    ) -> str:
        if status is ArtifactStatus.REVIEW:
            if confidence is None:
                return "tier: review (no evidence to score)"
            return f"tier: review (impact {impact:g} >= {self.impact_cut:g})"
        band = {
            ArtifactStatus.AUTO_ACCEPTED: f">= {self.conf_high:g}",
            ArtifactStatus.PROVISIONAL: f"in [{self.conf_low:g}, {self.conf_high:g})",
            ArtifactStatus.HIDDEN: f"< {self.conf_low:g}",
        }[status]
        shown = "none" if impact is None else f"{impact:g}"
        return (
            f"tier: {status.value} (confidence {confidence} {band}, "
            f"impact {shown} < {self.impact_cut:g})"
        )


# ------------------------------------------------------------------ the stage

SETTLED = frozenset({ArtifactStatus.APPROVED, ArtifactStatus.REJECTED})
"""A person's decision: scoring and tiering leave these alone (stale artifacts too)."""
SPOT_CHECK = "spot-check: "
"""Reason prefix of a spot check; recalibration (P2.4) counts how they were decided."""
RE_REVIEWABLE = frozenset({ArtifactStatus.PROPOSED, ArtifactStatus.REVIEW})
"""Where a changed, once-decided artifact can be: a stage just re-proposed it, or it already
waits for re-review. Tiering looks up the history of these only."""


class ScoringStage:
    """Source-level stage, last in a run: rescores every open artifact from its current
    evidence and the current join graph and, with a ``TierPolicy``, puts it in its tier. One
    new version only when a score or the tier changes; the author is kept."""

    name = "scoring"
    every_run = True

    def __init__(self, model: ConfidenceModel, tiers: TierPolicy | None = None) -> None:
        self._model = model
        self._tiers = tiers

    async def run(
        self,
        context: StageContext,
        objects: Sequence[CatalogObject],
        changed: frozenset[ObjectRef] | None,
    ) -> None:
        del objects, changed  # scores depend on evidence and joins, read fresh every run
        catalog = context.catalog
        artifacts = list(await catalog.list_artifacts(context.source_id))
        evidence = await catalog.latest_evidence(context.source_id)
        impact = impacts(artifacts)
        now = context.clock.now()
        for artifact in artifacts:
            if artifact.kind not in self._model.combine:
                continue  # not a scored kind (a calibration report, say)
            if artifact.status in SETTLED or is_stale(artifact):
                continue
            items = evidence.get(artifact.artifact_id, ())
            confidence = self._model.confidence(artifact.kind, items)
            if confidence is None:
                confidence = artifact.confidence
            new_impact = impact.get(artifact.artifact_id, artifact.impact)
            status = self._tiers.tier(confidence, new_impact) if self._tiers else artifact.status
            tier_reason = self._tiers.explain(status, confidence, new_impact) if self._tiers else ""
            if (
                self._tiers
                and status is ArtifactStatus.AUTO_ACCEPTED
                and self._tiers.sampled(artifact.artifact_id, artifact.payload)
            ):
                # nobody looks at auto-accepted artifacts, so a person checks a sample of them
                status = ArtifactStatus.REVIEW
                tier_reason = (
                    f"{SPOT_CHECK}{tier_reason.removeprefix('tier: ')}, "
                    f"sampled at {self._tiers.spotcheck_rate:g}"
                )
                context.count("spot_checks")
            if self._tiers and artifact.status in RE_REVIEWABLE:
                # a person decided an earlier version: what changed goes back to a person
                decided = last_decision(await catalog.artifact_history(artifact.artifact_id))
                if decided is not None:
                    status = ArtifactStatus.REVIEW
                    tier_reason = (
                        f"re-review: changed since {decided.status.value} in v{decided.version}"
                    )
            context.count(f"tier_{status.value}")
            current = (artifact.confidence, artifact.impact, artifact.status)
            if (confidence, new_impact, status) == current:
                continue
            reason = (
                tier_reason
                if self._tiers and status is not artifact.status
                else (
                    f"scored: confidence {artifact.confidence} -> {confidence}, "
                    f"impact {artifact.impact} -> {new_impact}"
                )
            )
            await catalog.save_artifact(
                ArtifactDraft(
                    source_id=artifact.source_id,
                    kind=artifact.kind,
                    subject=artifact.subject,
                    payload=artifact.payload,
                    status=status,
                    confidence=confidence,
                    impact=new_impact,
                    updated_by=artifact.updated_by,
                    reason=reason,
                ),
                items,
                now,
            )
            context.count("rescored")
