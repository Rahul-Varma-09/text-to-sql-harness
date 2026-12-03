"""Rule-based column grouping: every column gets one of eight groups, or is left for the LLM.

Groups that need special handling: audit, IDs, money, status, date and time. Groups for the
rest, so no column goes unlabelled: measures (quantities that add up), free text (payloads,
comments, addresses: kept out of filters and prompts) and attributes (descriptive values to
group or filter by). A text column holding numbers is also proposed as a data-quality item
(``kind="numeric_text"``) for the review queue.

Each rule contributes a scored signal from one kind of evidence: the column's name, its type
family (engine-neutral: ClickHouse, Postgres and SQLite types all map onto the same families),
whether it is part of the primary key, or its profile (how many distinct values). A column's
group is the one with the highest total, ties broken by ``PRECEDENCE`` (so ``created_at`` is
audit, not plain datetime). Groups below ``min_confidence`` are left for LLM enrichment (P1.8).

Results are stored as catalog artifacts, one per column (``kind="column_group"``), with each
fired rule as evidence, so the review queue (P2.3) gets per-column items with history.
"""

import re
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import JsonValue

from harness.core import (
    Artifact,
    ArtifactDraft,
    ArtifactStatus,
    CatalogObject,
    ColumnProfile,
    EvidenceItem,
)
from harness.knowledge.ingest import StageContext
from harness.knowledge.naming import Vocabulary

if TYPE_CHECKING:  # the glossary module imports ColumnGroup from here
    from harness.knowledge.glossary import Glossary

ARTIFACT_KIND = "column_group"
NUMERIC_TEXT_KIND = "numeric_text"
"""A text column whose values are all numbers: a person decides whether its type is wrong."""
CONFIDENCE_CAP = 0.99
"""The most confidence evidence alone earns, in every stage and in scoring (P2.1)."""
STALE = "stale"
"""Payload flag a stage sets when it hides an artifact whose subject is gone or no longer
matches. It tells stale artifacts (history) apart from ones tiering hid for low confidence
(P2.2), and a fresh proposal never carries it, so a subject that comes back starts over."""


def is_stale(artifact: Artifact) -> bool:
    return bool(artifact.payload.get(STALE))


def stale_payload(payload: dict[str, JsonValue]) -> dict[str, JsonValue]:
    return {**payload, STALE: True}


UPDATED_BY = "rules:column_groups"
TYPE_CHECK_BY = "rules:column_types"
NUMERIC_TEXT_CONFIDENCE = 0.9
"""Sure the values are numbers; whether the type is wrong is the reviewer's call."""
NUMERIC_TEXT_EXAMPLES = 3


class ColumnGroup(StrEnum):
    AUDIT = "audit"
    ID = "id"
    MONEY = "money"
    STATUS = "status"
    DATETIME = "datetime"
    MEASURE = "measure"
    TEXT = "text"
    ATTRIBUTE = "attribute"


PRECEDENCE: tuple[ColumnGroup, ...] = (
    ColumnGroup.AUDIT,
    ColumnGroup.ID,
    ColumnGroup.MONEY,
    ColumnGroup.STATUS,
    ColumnGroup.DATETIME,
    ColumnGroup.MEASURE,
    ColumnGroup.TEXT,
    ColumnGroup.ATTRIBUTE,
)
"""Ties go to the earlier group: the specific ones first, ``attribute`` (the fallback) last."""


class TypeFamily(StrEnum):
    INT = "int"
    DECIMAL = "decimal"
    FLOAT = "float"
    STRING = "string"
    BOOL = "bool"
    DATE = "date"
    DATETIME = "datetime"
    UUID = "uuid"
    ENUM = "enum"
    OTHER = "other"


_WRAPPER = re.compile(r"^(?:nullable|lowcardinality)\((.*)\)$")
_FAMILY_PATTERNS: tuple[tuple[str, TypeFamily], ...] = (
    (r"^(?:decimal|numeric)\b", TypeFamily.DECIMAL),
    (r"^(?:float\d*|double(?: precision)?|real)\b", TypeFamily.FLOAT),
    (r"^(?:u?int\d*|integer|bigint|smallint|tinyint|(?:big|small)?serial)\b", TypeFamily.INT),
    (r"^bool(?:ean)?\b", TypeFamily.BOOL),
    (
        r"^(?:datetime(?:64)?|timestamp(?:tz)?)\b|^timestamp with(?:out)? time zone",
        TypeFamily.DATETIME,
    ),
    (r"^(?:date(?:32)?)\b", TypeFamily.DATE),
    (r"^uuid\b", TypeFamily.UUID),
    (r"^enum\d*\b", TypeFamily.ENUM),
    (r"^(?:string|text|varchar|char|character(?: varying)?|fixedstring)\b", TypeFamily.STRING),
)
_FAMILIES = tuple((re.compile(pattern), family) for pattern, family in _FAMILY_PATTERNS)


def type_family(native_type: str) -> TypeFamily:
    """Engine-neutral family of a native type, unwrapping Nullable(...) and LowCardinality(...)."""
    text = native_type.strip().lower()
    while match := _WRAPPER.match(text):
        text = match.group(1).strip()
    for pattern, family in _FAMILIES:
        if pattern.match(text):
            return family
    return TypeFamily.OTHER


NUMERIC = {TypeFamily.INT, TypeFamily.DECIMAL, TypeFamily.FLOAT}
TEMPORAL = {TypeFamily.DATE, TypeFamily.DATETIME}

AUDIT_TIME = re.compile(
    r"^_?((oms|crm|erp|wms|sap|src|sys|etl|dw|db|last|record|row)_)?"
    r"(created|updated|modified|deleted|inserted|loaded|ingested|synced|processed)"
    r"_(at|on|ts|time|date)$"
)
"""Bookkeeping times, optionally prefixed by the system that wrote them (``oms_updated_at``,
``crm_loaded_at``, ``last_updated_ts``)."""
AUDIT_ACTOR = re.compile(r"^_?(created|updated|modified|deleted|inserted)_by$")
AUDIT_OTHER = re.compile(r"^(_?etl_\w+|row_version|_?batch_id|_?ingest_\w+)$")
ID_NAME = re.compile(
    r"^(?!\w*status)(id|\w+_id|\w+_key|\w+_code|uuid|\w+_uuid|guid|\w+_(no|num|number))$"
)
"""Identifiers and business keys (``fc_code``, ``shift_code``); status codes are statuses."""
TIME_NAME = re.compile(r"(_at|_on|_date|_time|_ts)$|^(date|timestamp|time|datetime)$")
STATUS_NAME = re.compile(
    r"^(status|state|stage|\w+_status|\w+_state|\w+_stage|is_\w+|has_\w+|\w+_flag"
    r"|(\w+_)?status_code)$"
)
FLAG_NAME = re.compile(r"^(is|has)_\w+$")
"""Yes/no questions as names: ``is_active``, ``has_returns``."""
MONEY_TOKENS = frozenset(
    {"amount", "price", "cost", "revenue", "salary", "wage", "wages", "total", "subtotal", "fee",
     "fees", "tax", "refund", "balance", "gmv", "payment", "spend", "budget", "mrp", "charge",
     "charges", "earnings", "income", "paid", "payout", "discount", "value", "incentive",
     "penalty", "sales"}
)  # fmt: skip
NOT_MONEY_TOKENS = frozenset(
    {"rate", "pct", "percent", "percentage", "ratio", "share", "qty", "quantity", "count", "units",
     "score", "points", "id", "key", "at", "on", "date", "flag", "orders", "shipments", "trips",
     "items", "crates", "boxes", "days", "km", "customers", "users", "threshold", "cap"}
)  # fmt: skip
MEASURE_TOKENS = frozenset(
    {"count", "counts", "cnt", "qty", "quantity", "quantities", "num", "volume", "volumn",
     "weight", "distance", "duration", "minutes", "mins", "hours", "hrs", "seconds", "secs",
     "days", "km", "kms", "kg", "kgs", "percent", "pct", "percentage", "rate", "ratio", "share",
     "score", "points", "units", "crates", "boxes", "orders", "shipments", "trips", "items",
     "customers", "users", "deliveries", "delivered", "attempts", "attempted", "productivity",
     "utilisation", "utilization", "capacity", "length", "width", "height", "size", "speed",
     "avg", "average", "mean", "median", "min", "max", "sum", "efficiency", "load"}
)  # fmt: skip
"""Words that name a quantity: counts, sizes, durations, shares, scores (money has its own)."""
GLUED_MEASURE = re.compile(
    r"(count|cnt|qty|quantity|volume|volumn|weight|distance|duration|percent|pct|ratio|score"
    r"|points|units|kms?|kgs?|hours|hrs|minutes|mins|seconds|secs|days)$"
)
"""The same at the end of a name written without separators (``returnqty``)."""
LABEL_NUMBER_TOKENS = frozenset(
    {"pincode", "pincodes", "pin", "zip", "zipcode", "postal", "postcode", "phone", "mobile",
     "lat", "latitude", "lng", "lon", "longitude", "year", "month", "week", "weekday", "quarter",
     "hour", "version", "seq", "sequence", "rank", "level", "idx", "index", "priority", "tier",
     "grade"}
)  # fmt: skip
"""Numbers that label rather than measure: places, contacts, calendar parts, ranks."""
ATTRIBUTE_TOKENS = frozenset(
    {"name", "names", "city", "state", "country", "region", "zone", "area", "cluster", "hub",
     "location", "locality", "type", "category", "categories", "class", "segment", "brand",
     "channel", "mode", "method", "source", "gender", "label", "title", "designation", "role",
     "department", "dept", "vendor", "transporter", "partner", "company", "merchant", "store",
     "warehouse", "language", "currency", "email", "group", "team", "shift", "slot", "route",
     "reason"}
    | LABEL_NUMBER_TOKENS
)  # fmt: skip
"""Words that name something descriptive to group or filter by."""
TEXT_TOKENS = frozenset(
    {"payload", "raw", "json", "body", "description", "desc", "comment", "comments", "remark",
     "remarks", "note", "notes", "message", "msg", "address", "text", "html", "xml",
     "response", "request", "metadata", "meta", "blob", "content", "instructions", "details"}
)  # fmt: skip
"""Words that name free text or a payload: nothing to group or filter by."""
RULE_WORDS = (
    MONEY_TOKENS
    | NOT_MONEY_TOKENS
    | MEASURE_TOKENS
    | ATTRIBUTE_TOKENS
    | TEXT_TOKENS
    | frozenset(
        {"id", "key", "code", "uuid", "guid", "status", "state", "stage", "is", "has", "flag",
         "created", "updated", "modified", "deleted", "inserted", "loaded", "ingested", "synced",
         "processed", "by", "at", "on", "ts", "time", "date", "timestamp", "datetime", "etl",
         "batch", "row", "last", "record", "no", "num", "number"}
    )
)  # fmt: skip
"""Words the rules look for: always in the vocabulary that splits glued names, so
``isactive`` reads as is + active and ``fccode`` as fc + code."""
LONG_TEXT = 80
"""A sampled value at least this long is prose or a payload, not a label."""
_NUMBER = re.compile(r"^[-+]?(\d{1,3}(,\d{3})+|\d+)(\.\d+)?%?$|^[-+]?\.\d+$")
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def name_tokens(name: str) -> frozenset[str]:
    """Lower-case words of a column name, split on separators and camelCase:
    ``hdDeliveredShipmentsVolumn`` -> hd, delivered, shipments, volumn."""
    return frozenset(
        w.lower() for part in re.split(r"[^A-Za-z0-9]+", name) for w in _WORDS.findall(part)
    )


def is_number(text: str) -> bool:
    return bool(_NUMBER.match(text.strip()))


@dataclass(frozen=True)
class Signal:
    rule: str
    group: ColumnGroup
    score: float
    detail: str


@dataclass(frozen=True)
class ColumnFacts:
    name: str
    native_type: str
    in_primary_key: bool = False
    distinct: int | None = None
    """Distinct estimate from the profile, if profiled."""
    samples: tuple[str, ...] = ()
    """Text values from the profile (its most frequent values), for the value-based rules."""
    canonical: str | None = None
    """The name in snake_case with glued words split by the source's vocabulary
    (``fccode`` -> ``fc_code``); the rules read this. None: the name as written."""

    @property
    def key(self) -> str:
        """What the name rules match: the normalised name, lower-case."""
        return (self.canonical or self.name).lower()

    @property
    def family(self) -> TypeFamily:
        return type_family(self.native_type)

    @property
    def tokens(self) -> frozenset[str]:
        return name_tokens(self.canonical or self.name)

    @property
    def numeric_text(self) -> bool:
        """A text column whose sampled values are all numbers (at least two of them)."""
        return (
            self.family is TypeFamily.STRING
            and len(self.samples) >= 2
            and all(is_number(v) for v in self.samples)
        )

    @property
    def free_text_values(self) -> bool:
        """Sampled values that read as prose or a payload: long, or shaped like JSON."""
        return any(len(v) >= LONG_TEXT or v.lstrip()[:1] in {"{", "["} for v in self.samples)


@dataclass(frozen=True)
class Grouping:
    column: str
    group: ColumnGroup | None
    confidence: float
    signals: tuple[Signal, ...]
    """The signals behind the chosen group (all signals when no group was chosen)."""


def _audit(c: ColumnFacts) -> list[Signal]:
    name = c.key
    if AUDIT_TIME.match(name):
        if c.family not in TEMPORAL:
            return []
        return [
            Signal("audit_name", ColumnGroup.AUDIT, 0.7, f"{c.name} is an audit timestamp name"),
            Signal("audit_type", ColumnGroup.AUDIT, 0.25, f"{c.native_type} is temporal"),
        ]
    if AUDIT_ACTOR.match(name):
        if c.family not in {TypeFamily.STRING, TypeFamily.INT, TypeFamily.UUID}:
            return []
        return [
            Signal("audit_name", ColumnGroup.AUDIT, 0.7, f"{c.name} records who changed the row"),
            Signal("audit_type", ColumnGroup.AUDIT, 0.25, f"{c.native_type} can identify a user"),
        ]
    if AUDIT_OTHER.match(name):
        return [Signal("audit_name", ColumnGroup.AUDIT, 0.7, f"{c.name} is pipeline bookkeeping")]
    return []


def _id(c: ColumnFacts) -> list[Signal]:
    if c.family in NUMERIC - {TypeFamily.INT} or c.family in TEMPORAL | {TypeFamily.BOOL}:
        return []
    signals = []
    if ID_NAME.match(c.key):
        signals.append(
            Signal("id_name", ColumnGroup.ID, 0.55, f"{c.name} is named like an identifier")
        )
    if c.in_primary_key:
        signals.append(
            Signal(
                "primary_key", ColumnGroup.ID, 0.3 if signals else 0.5, "part of the primary key"
            )
        )
    if signals and c.family in {TypeFamily.INT, TypeFamily.UUID, TypeFamily.STRING}:
        signals.append(
            Signal("id_type", ColumnGroup.ID, 0.1, f"{c.native_type} suits an identifier")
        )
    return signals


def _money(c: ColumnFacts) -> list[Signal]:
    tokens = c.tokens
    hits = tokens & MONEY_TOKENS
    if not hits or tokens & NOT_MONEY_TOKENS:
        return []
    named = f"{c.name} names a money quantity ({', '.join(sorted(hits))})"
    if c.numeric_text:  # an amount stored as text: still money (and flagged for review)
        return [
            Signal("money_name", ColumnGroup.MONEY, 0.55, named),
            Signal("numeric_text", ColumnGroup.MONEY, 0.15, "its text values are all numbers"),
        ]
    if c.family not in NUMERIC:
        return []
    type_score = {TypeFamily.DECIMAL: 0.4, TypeFamily.FLOAT: 0.3, TypeFamily.INT: 0.2}[c.family]
    return [
        Signal("money_name", ColumnGroup.MONEY, 0.55, named),
        Signal("money_type", ColumnGroup.MONEY, type_score, f"{c.native_type} holds amounts"),
    ]


def _status(c: ColumnFacts, max_distinct: int) -> list[Signal]:
    if c.distinct is not None and c.distinct > max_distinct:
        return []
    signals = []
    named = bool(STATUS_NAME.match(c.key))
    if named:
        signals.append(
            Signal("status_name", ColumnGroup.STATUS, 0.5, f"{c.name} is named like a status")
        )
    if c.family in {TypeFamily.BOOL, TypeFamily.ENUM}:
        score = 0.3 if named else 0.55
        signals.append(
            Signal("status_type", ColumnGroup.STATUS, score, f"{c.native_type} has fixed values")
        )
    elif named and c.family is TypeFamily.STRING:
        signals.append(
            Signal("status_type", ColumnGroup.STATUS, 0.15, f"{c.native_type} can hold labels")
        )
    elif c.family is TypeFamily.INT and FLAG_NAME.match(c.key):
        # is_*/has_* stored as an integer (ClickHouse UInt8): a 0/1 flag, like a Bool
        signals.append(
            Signal("status_type", ColumnGroup.STATUS, 0.3, f"{c.native_type} holds a 0/1 flag")
        )
    if signals and c.distinct is not None:
        signals.append(
            Signal(
                "low_cardinality",
                ColumnGroup.STATUS,
                0.25,
                f"{c.distinct} distinct values (at most {max_distinct})",
            )
        )
    return signals


def _time_named(c: ColumnFacts) -> bool:
    """Named like a date or time, also in camelCase (``LogDate``, ``slotEndTime``)."""
    words = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+", c.name)
    camel = bool(words) and words[-1].lower() in {"date", "time", "ts", "timestamp", "datetime"}
    return bool(TIME_NAME.search(c.key)) or camel


def _datetime(c: ColumnFacts) -> list[Signal]:
    signals = []
    if c.family in TEMPORAL:
        signals.append(
            Signal("temporal_type", ColumnGroup.DATETIME, 0.7, f"{c.native_type} is temporal")
        )
    if _time_named(c):
        score = 0.25 if signals else 0.45  # a date-like name on a text column is a weak hint
        signals.append(
            Signal("time_name", ColumnGroup.DATETIME, score, f"{c.name} is named like a time")
        )
    return signals


def _measured(c: ColumnFacts) -> bool:
    return bool(c.tokens & MEASURE_TOKENS) or bool(GLUED_MEASURE.search(c.key))


def _measure(c: ColumnFacts) -> list[Signal]:
    numeric = c.family in NUMERIC
    if not (numeric or c.numeric_text):
        return []
    named = _measured(c)
    if not named and c.tokens & LABEL_NUMBER_TOKENS:
        return []  # a number that labels (pincode, year, rank): an attribute
    signals = []
    if named:
        signals.append(
            Signal("measure_name", ColumnGroup.MEASURE, 0.55, f"{c.name} names a quantity")
        )
    if numeric:
        # a number with no telling name is only a weak hint: the LLM decides
        score = 0.2 if named else 0.35
        signals.append(
            Signal("measure_type", ColumnGroup.MEASURE, score, f"{c.native_type} is numeric")
        )
    elif named:
        signals.append(
            Signal("numeric_text", ColumnGroup.MEASURE, 0.15, "its text values are all numbers")
        )
    return signals


def _text(c: ColumnFacts) -> list[Signal]:
    if c.family is not TypeFamily.STRING:
        return []
    signals = []
    if c.tokens & TEXT_TOKENS:
        signals.append(
            Signal("text_name", ColumnGroup.TEXT, 0.55, f"{c.name} is named like free text")
        )
    if c.free_text_values:
        signals.append(
            Signal("text_values", ColumnGroup.TEXT, 0.45, "its values are long or JSON-shaped")
        )
    if signals:
        signals.append(Signal("text_type", ColumnGroup.TEXT, 0.15, f"{c.native_type} holds text"))
    return signals


def _attribute(c: ColumnFacts, max_distinct: int) -> list[Signal]:
    if c.in_primary_key or _time_named(c):
        return []  # keys identify the row, and dates kept as text are the time rules' call
    labelled_number = (
        c.family in NUMERIC and bool(c.tokens & LABEL_NUMBER_TOKENS) and not _measured(c)
    )
    if c.family not in {TypeFamily.STRING, TypeFamily.ENUM} and not labelled_number:
        return []
    if c.numeric_text and _measured(c):
        return []  # a quantity stored as text is a measure
    signals = []
    named = bool(c.tokens & ATTRIBUTE_TOKENS)
    if named:
        signals.append(
            Signal(
                "attribute_name", ColumnGroup.ATTRIBUTE, 0.5, f"{c.name} names a descriptive value"
            )
        )
    if labelled_number:
        signals.append(
            Signal(
                "attribute_type", ColumnGroup.ATTRIBUTE, 0.15, f"{c.native_type} used as a label"
            )
        )
    else:
        score = 0.15 if named else 0.25
        signals.append(
            Signal("attribute_type", ColumnGroup.ATTRIBUTE, score, f"{c.native_type} holds labels")
        )
        if c.distinct is not None and c.distinct <= max_distinct:
            signals.append(
                Signal(
                    "few_values",
                    ColumnGroup.ATTRIBUTE,
                    0.25,
                    f"{c.distinct} distinct values (at most {max_distinct})",
                )
            )
    return signals


GLOSSARY_SCORE = 0.7
"""A steward's glossary entry is strong evidence: it decides unless a more specific rule
(a key, an audit time) scores higher or ties ahead of it on precedence."""


def _glossary(c: ColumnFacts, glossary: Glossary | None) -> list[Signal]:
    term = glossary.match(c.key.split("_")) if glossary else None
    if term is None:
        return []
    return [
        Signal("glossary", term.group, GLOSSARY_SCORE, f"glossary: {term.term} — {term.meaning}")
    ]


def classify(
    column: ColumnFacts, *, status_max_distinct: int, glossary: Glossary | None = None
) -> Grouping:
    signals = (
        _glossary(column, glossary)
        + _audit(column)
        + _id(column)
        + _money(column)
        + _status(column, status_max_distinct)
        + _datetime(column)
        + _measure(column)
        + _text(column)
        + _attribute(column, status_max_distinct)
    )
    totals = {g: sum(s.score for s in signals if s.group is g) for g in PRECEDENCE}
    best = max(PRECEDENCE, key=lambda g: (totals[g], -PRECEDENCE.index(g)))
    if totals[best] <= 0:
        return Grouping(column.name, None, 0.0, tuple(signals))
    chosen = tuple(s for s in signals if s.group is best)
    return Grouping(column.name, best, round(min(CONFIDENCE_CAP, totals[best]), 4), chosen)


def _samples(profile: ColumnProfile | None) -> tuple[str, ...]:
    if profile is None:
        return ()
    return tuple(v for v, _ in profile.top_values if isinstance(v, str) and v.strip())


def column_facts(
    obj: CatalogObject,
    profiles: dict[str, ColumnProfile],
    vocabulary: Vocabulary | None = None,
) -> list[ColumnFacts]:
    primary = set(obj.object.primary_key)
    return [
        ColumnFacts(
            name=c.name,
            native_type=c.native_type,
            in_primary_key=c.name in primary,
            distinct=profiles[c.name].distinct_estimate if c.name in profiles else None,
            samples=_samples(profiles.get(c.name)),
            canonical=vocabulary.canonical(c.name) if vocabulary else None,
        )
        for c in obj.object.columns
    ]


class ColumnGroupStage:
    """Groups an object's columns and stores one artifact per grouped column. Columns that
    no longer match keep their artifact, hidden, with the reason."""

    name = "column_groups"

    def __init__(
        self,
        *,
        status_max_distinct: int,
        min_confidence: float,
        glossary: Glossary | None = None,
    ) -> None:
        self._max_distinct = status_max_distinct
        self._min_confidence = min_confidence
        self._glossary = glossary
        self._learned: tuple[str, Vocabulary] | None = None

    def _vocabulary(self, context: StageContext, obj: CatalogObject) -> Vocabulary:
        """Learned once per run from every column name the source reported."""
        if self._learned is None or self._learned[0] != context.run_id:
            objects = context.objects or (obj.object,)
            names = [c.name for o in objects for c in o.columns]
            known = RULE_WORDS | (self._glossary.words if self._glossary else frozenset())
            self._learned = (context.run_id, Vocabulary.learn(names, known))
        return self._learned[1]

    async def run(self, context: StageContext, obj: CatalogObject) -> None:
        ref = obj.object.ref
        prefix = f"{ref.namespace}.{ref.name}."
        profiles = {
            p.profile.column: p.profile for p in await context.catalog.get_profiles(obj.object_id)
        }
        existing = {
            a.subject: a
            for a in await context.catalog.list_artifacts(context.source_id, kind=ARTIFACT_KIND)
            if a.subject.startswith(prefix)
        }
        now = context.clock.now()
        flags = {
            a.subject: a
            for a in await context.catalog.list_artifacts(context.source_id, kind=NUMERIC_TEXT_KIND)
            if a.subject.startswith(prefix)
        }
        vocabulary = self._vocabulary(context, obj)
        for facts in column_facts(obj, profiles, vocabulary):
            grouping = classify(
                facts, status_max_distinct=self._max_distinct, glossary=self._glossary
            )
            subject = prefix + facts.name
            if numbers_as_text(facts, grouping):
                await self._flag(context, obj, facts, flags.pop(subject, None), now)
            current = existing.pop(subject, None)
            if grouping.group is None or grouping.confidence < self._min_confidence:
                context.count("ungrouped")
                if current is not None:
                    existing[subject] = current  # hidden below
                continue
            payload: dict[str, JsonValue] = {
                "object": f"{ref.namespace}.{ref.name}",
                "column": facts.name,
                "group": grouping.group.value,
                "native_type": facts.native_type,
                "type_family": facts.family.value,
            }
            # the same conclusion keeps its tier or a reviewer's decision; a stale artifact's
            # payload carries the stale flag, so one that comes back starts over as proposed
            keep_status = current is not None and current.payload == payload
            await context.catalog.save_artifact(
                ArtifactDraft(
                    source_id=context.source_id,
                    kind=ARTIFACT_KIND,
                    subject=subject,
                    payload=payload,
                    status=current.status if keep_status and current else ArtifactStatus.PROPOSED,
                    confidence=grouping.confidence,
                    impact=current.impact if current else None,  # scoring owns impact
                    updated_by=UPDATED_BY,
                    reason=f"rules: {', '.join(s.rule for s in grouping.signals)}",
                ),
                [
                    EvidenceItem(
                        kind=s.rule,
                        score=min(1.0, s.score),
                        details={"detail": s.detail},
                        observed_at=now,
                        run_id=context.run_id,
                    )
                    for s in grouping.signals
                ],
                now,
            )
            context.count("grouped")
        for flag in flags.values():  # the column holds non-numbers now, or is gone
            if not is_stale(flag):
                await self._retire(context, flag, "its values are no longer all numbers", now)
        for subject, stale in existing.items():
            if is_stale(stale) or stale.updated_by.startswith("llm:"):
                continue  # LLM-proposed groups are managed by the enrichment stage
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
                    reason="the column no longer matches any grouping rule, or no longer exists",
                ),
                history[-1].evidence if history else [],
                now,
            )
            context.count("groups_hidden")

    async def _flag(
        self,
        context: StageContext,
        obj: CatalogObject,
        facts: ColumnFacts,
        current: Artifact | None,
        now: datetime,
    ) -> None:
        ref = obj.object.ref
        integers = all(is_number(v) and not re.search(r"[.%]", v) for v in facts.samples)
        payload: dict[str, JsonValue] = {
            "object": f"{ref.namespace}.{ref.name}",
            "column": facts.name,
            "native_type": facts.native_type,
            "suggested_type": "integer" if integers else "decimal",
            "examples": list(facts.samples[:NUMERIC_TEXT_EXAMPLES]),
        }
        keep = current is not None and current.payload == payload  # a decision stands
        await context.catalog.save_artifact(
            ArtifactDraft(
                source_id=context.source_id,
                kind=NUMERIC_TEXT_KIND,
                subject=f"{payload['object']}.{facts.name}",
                payload=payload,
                status=current.status if keep and current else ArtifactStatus.REVIEW,
                confidence=NUMERIC_TEXT_CONFIDENCE,
                impact=current.impact if current else None,
                updated_by=TYPE_CHECK_BY,
                reason=(
                    f"{facts.native_type} column whose sampled values are all numbers: store it as"
                    f" {payload['suggested_type']} so it sorts, sums and filters as a number"
                ),
            ),
            [
                EvidenceItem(
                    kind="numeric_values",
                    score=NUMERIC_TEXT_CONFIDENCE,
                    details={
                        "detail": f"all {len(facts.samples)} sampled values are numbers, e.g. "
                        + ", ".join(facts.samples[:NUMERIC_TEXT_EXAMPLES])
                    },
                    observed_at=now,
                    run_id=context.run_id,
                )
            ],
            now,
        )
        context.count("numeric_text")

    async def _retire(
        self, context: StageContext, flag: Artifact, reason: str, now: datetime
    ) -> None:
        history = await context.catalog.artifact_history(flag.artifact_id)
        await context.catalog.save_artifact(
            ArtifactDraft(
                source_id=context.source_id,
                kind=flag.kind,
                subject=flag.subject,
                payload=stale_payload(flag.payload),
                status=ArtifactStatus.HIDDEN,
                confidence=flag.confidence,
                impact=flag.impact,
                updated_by=TYPE_CHECK_BY,
                reason=reason,
            ),
            history[-1].evidence if history else [],
            now,
        )


NUMBER_IS_LABEL = frozenset(
    {ColumnGroup.ID, ColumnGroup.STATUS, ColumnGroup.DATETIME, ColumnGroup.AUDIT}
)
"""Groups whose values are fine as text even when they look numeric (codes, keys, states)."""


CODE_FRAGMENTS = re.compile(
    r"phone|mobile|contact|whatsapp|otp|pincode|zipcode|postcode|postal|aadhaar|aadhar|gstin|imei"
    r"|msisdn|ifsc|account_?no|acc_?no|vehicle_?no|vehicleno"
)
"""Name fragments of codes kept as text, matched anywhere: glued names (``shippingphone``,
``customercontactno``) have no separate words to match."""
CODE_MIN_DIGITS = 6


def looks_like_code(samples: tuple[str, ...]) -> bool:
    """Whole numbers that all have the same number of digits (6 or more): phone numbers,
    pincodes, account numbers. Quantities vary in length."""
    digits = [v.strip() for v in samples]
    return (
        bool(digits)
        and all(d.isdigit() for d in digits)
        and len({len(d) for d in digits}) == 1
        and len(digits[0]) >= CODE_MIN_DIGITS
    )


def numbers_as_text(facts: ColumnFacts, grouping: Grouping) -> bool:
    """Whether to flag the column: its text values are all numbers, and it isn't a key, a
    status, a time or a code people keep as text on purpose (pincode, phone, ...)."""
    if not facts.numeric_text or grouping.group in NUMBER_IS_LABEL:
        return False
    kept_as_text = (LABEL_NUMBER_TOKENS - {"lat", "latitude", "lng", "lon", "longitude"}) | {
        "code",
        "id",
        "key",
    }
    if facts.tokens & kept_as_text or CODE_FRAGMENTS.search(facts.name.lower()):
        return False
    return not looks_like_code(facts.samples)
