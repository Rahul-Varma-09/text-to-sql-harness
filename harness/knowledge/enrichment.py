"""LLM enrichment: descriptions for objects and columns, and groups for the columns the rules
left ungrouped. Batched and hash-gated.

**Hash-gated.** Each object gets an input hash: its definition hash, the columns the rules
left ungrouped, and the prompt version. The object's description artifact records the hash
it was written from; an object whose hash is unchanged makes no call. Data alone never
changes the hash, so a second run without a schema change makes zero LLM calls.

**Batched.** Objects needing work are split into units of at most ``batch_columns`` columns
and packed into as few requests as fit (small tier, structured output).

**Failure-tolerant.** A failed call (unavailable, no recording, refusal, truncated or
invalid output) is counted as ``enrich_failed`` and saves nothing for the objects in it; the
run still succeeds and the next run retries them, because their hash was never recorded.

What the LLM writes is a proposal: descriptions and groups are artifacts like any other,
scored and reviewed in P2. Rule-based groups always win; a human-written or approved
description is never overwritten.
"""

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from pydantic import JsonValue, ValidationError

from harness.core import (
    PERSONAL,
    WITHHELD,
    Artifact,
    ArtifactDraft,
    ArtifactStatus,
    CatalogObject,
    ColumnProfile,
    CoreModel,
    EvidenceItem,
    HarnessError,
    LlmClient,
    LlmMessage,
    LlmRequest,
    LlmResponse,
    LlmTier,
    ObjectRef,
    personal_column,
    screen_text,
)
from harness.knowledge.grouping import ARTIFACT_KIND as GROUP_KIND
from harness.knowledge.grouping import ColumnGroup, is_stale, stale_payload, type_family
from harness.knowledge.ingest import StageContext

log = logging.getLogger(__name__)

PURPOSE = "enrichment"
PROMPT_VERSION = "2"
"""2: measure, text and attribute groups; every column should fit one, "none" is rare."""
DESCRIPTION_KIND = "description"
UPDATED_BY = "llm:enrichment"
MACHINE_AUTHORS = ("llm:", "rules:")
"""Authors that are not people: their artifacts never block a fresh proposal."""
LLM_EVIDENCE = "llm"
"""Evidence kind of an LLM proposal. Its score is set, not measured: scoring gives it the
current DESCRIPTION_CONFIDENCE / GROUP_CONFIDENCE, not what was stored when it was written."""
NO_GROUP = "none"
DESCRIPTION_CONFIDENCE = 0.7
GROUP_CONFIDENCE = 0.7
"""An LLM proposal is usable but not certain: between INGEST_CONF_LOW and INGEST_CONF_HIGH, so
tiering (P2.2) makes it provisional unless its impact sends it to review."""
EXAMPLE_MAX_CHARS = 40


def _example(value: object) -> str:
    """A profile example as the model reads it: screened (P10.6), then cut to length."""
    shown = screen_text(str(value))
    return shown if shown == WITHHELD else shown[:EXAMPLE_MAX_CHARS]


SYSTEM = """\
You document database tables for business analysts who will ask questions in plain language.

You get a JSON list of objects (tables or views) with their columns: name, native type,
nullability, any comment from the database, the group rules already assigned (or null),
profile statistics and a few example values.

For every object marked "describe_object": true, write one or two sentences on what one row
represents and what the object is used for. For other objects return an empty description.
For every column listed, write one short sentence on what it holds, in business terms.
For columns marked "needs_group": true, choose the group that fits best, or "none":
- audit: bookkeeping such as created_at, updated_by, load timestamps
- id: identifiers and keys
- money: monetary amounts
- status: states, flags and small fixed sets of labels
- datetime: dates and times that describe the business event
- measure: quantities that add up or average: counts, volumes, weights, durations, shares, scores
- text: free text or payloads nobody groups by: comments, addresses, JSON, messages
- attribute: descriptive values to group or filter by: names, places, types, categories, codes
Almost every column fits one of these; use "none" only when none applies.
For columns not marked "needs_group", return "none".

Base everything on the names, types, comments and values given. Do not invent business
rules you cannot see. Return every object and every column you were given, with names
exactly as given."""


class _Column(CoreModel):
    column: str
    description: str
    group: str


class _Object(CoreModel):
    object: str
    description: str
    columns: tuple[_Column, ...]


class _Answer(CoreModel):
    objects: tuple[_Object, ...]


GROUP_CHOICES = [*(g.value for g in ColumnGroup), NO_GROUP]

RESPONSE_SCHEMA: dict[str, JsonValue] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["objects"],
    "properties": {
        "objects": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["object", "description", "columns"],
                "properties": {
                    "object": {"type": "string"},
                    "description": {"type": "string"},
                    "columns": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["column", "description", "group"],
                            "properties": {
                                "column": {"type": "string"},
                                "description": {"type": "string"},
                                "group": {"type": "string", "enum": list(GROUP_CHOICES)},
                            },
                        },
                    },
                },
            },
        }
    },
}


def _label(ref: ObjectRef) -> str:
    return f"{ref.namespace}.{ref.name}"


@dataclass
class _Work:
    """One object needing enrichment: what to send, and what came back."""

    obj: CatalogObject
    input_hash: str
    rule_groups: dict[str, str]
    leftover: tuple[str, ...]
    profiles: Mapping[str, ColumnProfile]
    object_text: str | None = None
    columns: dict[str, _Column] = field(default_factory=dict)
    failed: bool = False
    model: str = ""

    @property
    def label(self) -> str:
        return _label(self.obj.object.ref)


@dataclass(frozen=True)
class _Unit:
    work: _Work
    columns: tuple[str, ...]
    describe_object: bool


def input_hash(object_hash: str, leftover: Sequence[str]) -> str:
    """What an object's enrichment depends on: definition, ungrouped columns, prompt."""
    payload = json.dumps(
        {"object_hash": object_hash, "leftover": sorted(leftover), "prompt": PROMPT_VERSION},
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


def pack(units: Sequence[_Unit], batch_columns: int) -> list[list[_Unit]]:
    """Greedy, order-preserving packing of units into batches of at most ``batch_columns``
    columns (a unit is never split; units are already at most that size)."""
    batches: list[list[_Unit]] = []
    size = 0
    for unit in units:
        if batches and size + len(unit.columns) <= batch_columns:
            batches[-1].append(unit)
            size += len(unit.columns)
        else:
            batches.append([unit])
            size = len(unit.columns)
    return batches


class EnrichmentStage:
    """Source-level stage that runs every run; the hash gate decides what is called."""

    name = "enrichment"
    every_run = True

    def __init__(
        self, llm: LlmClient, *, batch_columns: int, sample_values: int, max_tokens: int
    ) -> None:
        self._llm = llm
        self._batch_columns = batch_columns
        self._sample_values = sample_values
        self._max_tokens = max_tokens

    async def run(
        self,
        context: StageContext,
        objects: Sequence[CatalogObject],
        changed: frozenset[ObjectRef] | None,
    ) -> None:
        del changed  # the hash gate decides, so retries and forced runs behave the same
        catalog = context.catalog
        groups = await catalog.list_artifacts(context.source_id, kind=GROUP_KIND)
        descriptions = {
            a.subject: a
            for a in await catalog.list_artifacts(context.source_id, kind=DESCRIPTION_KIND)
        }
        rule_groups: dict[str, str] = {
            a.subject: str(a.payload["group"])
            for a in groups
            if not is_stale(a) and a.updated_by != UPDATED_BY
        }
        # columns the rules claimed and then let go (a hidden, stale claim): the LLM is asked
        # about them even when the object's inputs look unchanged
        withdrawn = {a.subject for a in groups if is_stale(a) and a.updated_by.startswith("rules:")}
        work: list[_Work] = []
        for obj in sorted(objects, key=lambda o: _label(o.object.ref)):
            prefix = _label(obj.object.ref) + "."
            names = [c.name for c in obj.object.columns]
            ruled = {n: rule_groups[prefix + n] for n in names if prefix + n in rule_groups}
            leftover = tuple(n for n in names if n not in ruled)
            digest = input_hash(obj.object_hash, leftover)
            current = descriptions.get(_label(obj.object.ref))
            gate = current is not None and not is_stale(current)
            reclaim = any(prefix + n in withdrawn for n in leftover)
            unchanged = current is not None and current.payload.get("input_hash") == digest
            if gate and unchanged and not reclaim:
                context.count("enrich_skipped")
                continue
            profiles = {
                p.profile.column: p.profile for p in await catalog.get_profiles(obj.object_id)
            }
            work.append(_Work(obj, digest, ruled, leftover, profiles))
        units = [
            _Unit(w, tuple(names[i : i + self._batch_columns]), describe_object=i == 0)
            for w in work
            for names in [[c.name for c in w.obj.object.columns]]
            for i in range(0, max(len(names), 1), self._batch_columns)
        ]
        for batch in pack(units, self._batch_columns):
            await self._call(context, batch)
        for item in work:
            if item.failed:
                context.count("enrich_failed")
                continue
            await self._save(context, item, descriptions, groups)
            context.count("enriched")
        await self._hide_stale(context, objects, descriptions, groups)

    # ------------------------------------------------------------------ the call

    def _prompt(self, batch: Sequence[_Unit]) -> str:
        entries = []
        for unit in batch:
            obj = unit.work.obj.object
            info = {c.name: c for c in obj.columns}
            columns = []
            for name in unit.columns:
                column = info[name]
                profile = unit.work.profiles.get(name)
                entry: dict[str, JsonValue] = {
                    "name": name,
                    "type": column.native_type,
                    "nullable": column.nullable,
                    "comment": screen_text(column.comment),
                    "group": unit.work.rule_groups.get(name),
                    "needs_group": name in unit.work.leftover,
                }
                if profile is not None:
                    entry["distinct"] = profile.distinct_estimate
                    entry["null_fraction"] = round(profile.null_fraction, 3)
                    entry["examples"] = (
                        [PERSONAL]  # personal data by column: no example leaves (P10.6, S4)
                        if personal_column(name)
                        else [
                            _example(value)
                            for value, _ in profile.top_values[: self._sample_values]
                        ]
                    )
                columns.append(entry)
            entries.append(
                {
                    "object": _label(obj.ref),
                    "kind": obj.kind.value,
                    "comment": screen_text(obj.comment),
                    "describe_object": unit.describe_object,
                    "primary_key": list(obj.primary_key),
                    "columns": columns,
                }
            )
        return json.dumps({"objects": entries}, ensure_ascii=False, sort_keys=True)

    async def _call(self, context: StageContext, batch: Sequence[_Unit]) -> None:
        request = LlmRequest(
            tier=LlmTier.SMALL,
            purpose=PURPOSE,
            system=SYSTEM,
            messages=(LlmMessage(role="user", content=self._prompt(batch)),),
            max_tokens=self._max_tokens,
            response_schema=RESPONSE_SCHEMA,
        )
        try:
            response = await self._llm.complete(request)
            context.count("llm_calls")
            answer = self._parse(response)
        except (HarnessError, ValidationError, ValueError) as exc:
            log.warning("enrichment call failed for %d unit(s): %s", len(batch), exc)
            for unit in batch:
                unit.work.failed = True
            return
        returned = {o.object: o for o in answer.objects}
        for unit in batch:
            got = returned.get(unit.work.label)
            if got is None:
                unit.work.failed = True
                continue
            if unit.describe_object:
                unit.work.object_text = got.description.strip() or None
            wanted = set(unit.columns)
            for column in got.columns:
                if column.column in wanted:
                    unit.work.columns[column.column] = column
            unit.work.model = response.model
            context.count("enrich_missing", len(wanted - set(unit.work.columns)))

    @staticmethod
    def _parse(response: LlmResponse) -> _Answer:
        if response.stop_reason not in {"end_turn", "stop_sequence"}:
            raise ValueError(f"unusable response: stop reason {response.stop_reason}")
        return _Answer.model_validate_json(response.text)

    # ------------------------------------------------------------------ saving

    async def _save(
        self,
        context: StageContext,
        item: _Work,
        descriptions: Mapping[str, Artifact],
        groups: Sequence[Artifact],
    ) -> None:
        obj = item.obj.object
        label = item.label
        now = context.clock.now()
        evidence = [
            EvidenceItem(
                kind=LLM_EVIDENCE,
                score=DESCRIPTION_CONFIDENCE,
                details={"model": item.model, "prompt_version": PROMPT_VERSION},
                observed_at=now,
                run_id=context.run_id,
            )
        ]
        by_subject = {a.subject: a for a in groups}
        types = {c.name: c.native_type for c in obj.columns}
        for name, column in sorted(item.columns.items()):
            subject = f"{label}.{name}"
            text = column.description.strip()
            if text:
                await self._propose(
                    context,
                    DESCRIPTION_KIND,
                    subject,
                    {"object": label, "column": name, "text": text},
                    descriptions.get(subject),
                    evidence,
                    DESCRIPTION_CONFIDENCE,
                )
                context.count("described_columns")
            if name not in item.leftover:
                continue
            current_group = by_subject.get(subject)
            if column.group == NO_GROUP or column.group not in GROUP_CHOICES:
                continue
            await self._propose(
                context,
                GROUP_KIND,
                subject,
                {
                    "object": label,
                    "column": name,
                    "group": column.group,
                    "native_type": types[name],
                    "type_family": type_family(types[name]).value,
                },
                current_group,
                evidence,
                GROUP_CONFIDENCE,
            )
            context.count("llm_grouped")
        # written last: the object's input hash marks the enrichment complete
        await self._propose(
            context,
            DESCRIPTION_KIND,
            label,
            {"object": label, "text": item.object_text or "", "input_hash": item.input_hash},
            descriptions.get(label),
            evidence,
            DESCRIPTION_CONFIDENCE,
            force=True,
        )

    async def _propose(
        self,
        context: StageContext,
        kind: str,
        subject: str,
        payload: dict[str, JsonValue],
        current: Artifact | None,
        evidence: list[EvidenceItem],
        confidence: float,
        *,
        force: bool = False,
    ) -> None:
        """Save an LLM proposal unless a person owns the current one. ``force`` (the object
        marker) still saves, keeping a human-written text, so the hash gate closes."""
        # a person's text or group stays; a stale one (the column changed) or one the rules
        # wrote (they no longer claim the column, or it wouldn't be asked about) does not
        human = (
            current is not None
            and not is_stale(current)
            and not current.updated_by.startswith(MACHINE_AUTHORS)
        )
        approved = current is not None and current.status is ArtifactStatus.APPROVED
        if (human or approved) and current is not None:
            context.count("kept_reviewed")
            if not force:
                return
            payload = {**current.payload, "input_hash": payload["input_hash"]}
        keep = current is not None and current.payload == payload
        await context.catalog.save_artifact(
            ArtifactDraft(
                source_id=context.source_id,
                kind=kind,
                subject=subject,
                payload=payload,
                status=current.status if keep and current else ArtifactStatus.PROPOSED,
                confidence=current.confidence if (human or approved) and current else confidence,
                impact=current.impact if current else None,  # scoring owns impact
                updated_by=current.updated_by if (human or approved) and current else UPDATED_BY,
                reason=f"llm enrichment (prompt v{PROMPT_VERSION})",
            ),
            evidence,
            context.clock.now(),
        )

    async def _hide_stale(
        self,
        context: StageContext,
        objects: Sequence[CatalogObject],
        descriptions: Mapping[str, Artifact],
        groups: Sequence[Artifact],
    ) -> None:
        """Hide LLM artifacts whose object or column is gone."""
        alive: set[str] = set()
        for obj in objects:
            label = _label(obj.object.ref)
            alive.add(label)
            alive.update(f"{label}.{c.name}" for c in obj.object.columns)
        stale = [a for a in descriptions.values() if a.subject not in alive]
        stale += [a for a in groups if a.updated_by == UPDATED_BY and a.subject not in alive]
        for artifact in stale:
            if is_stale(artifact):
                continue
            history = await context.catalog.artifact_history(artifact.artifact_id)
            await context.catalog.save_artifact(
                ArtifactDraft(
                    source_id=context.source_id,
                    kind=artifact.kind,
                    subject=artifact.subject,
                    payload=stale_payload(artifact.payload),
                    status=ArtifactStatus.HIDDEN,
                    confidence=artifact.confidence,
                    impact=artifact.impact,
                    updated_by=artifact.updated_by,
                    reason="the object or column no longer exists",
                ),
                history[-1].evidence if history else [],
                context.clock.now(),
            )
            context.count("enrich_hidden")
