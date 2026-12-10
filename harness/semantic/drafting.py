"""Metric drafting from query logs (P2.6): the aggregates people keep computing by hand become
draft metrics a person accepts, and only a Domain Head certifies.

**Mining** (``mine``). Each statement in a source's query log is parsed (sqlglot, the source's
dialect). Every projection of a ``SELECT`` that is one plain aggregate over one column of an
entity's table (``sum``, ``avg``, ``min``, ``max``, ``count``, ``count(DISTINCT x)``,
ClickHouse's ``uniq``/``uniqExact``, ``count(*)``) is an observation, with the ``WHERE``
conditions on that table read as metric filters:

- ``=``, ``!=``, ``IN``, ``NOT IN`` and comparisons with literals on a column that is one of
  the entity's dimensions become filters on that dimension;
- conditions on the entity's time columns are a time window, not part of what is counted,
  and are left out;
- anything else (an expression, a subquery, a column no dimension covers, a condition on
  another table of a join) makes the aggregate's meaning uncertain, so it isn't counted
  (``unmapped``).

Observations group by definition (entity, aggregation, column, filters); a definition some
metric of the entity already has is ``known`` and dropped. What is left, seen in at least
``METRIC_DRAFT_MIN_STATEMENTS`` statements, is a **candidate**, with how many statements and
users computed it, when it was last seen, the aliases they gave it and one example statement.

**Drafting** (``MetricDrafter``). The small model, with the ``metric-drafting`` skill, names
and describes candidates in batches: a member name, a description, synonyms and a format, or
``keep: false`` when the aggregate means nothing a business person would ask for (the sum of
an id). It never chooses what is computed: aggregation, column and filters come from the log.
A name that isn't an identifier, or clashes with a member of the entity or another draft, is
refused (``rejected``).

**The draft book** (``DraftBook``). Drafts are events on ``semantic:metric-drafts``
(``metric_draft.drafted``, ``.observed``, ``.accepted``, ``.dismissed``); the state is folded
from them. A definition is drafted once: later runs only refresh its counts (no LLM call), and
a dismissed draft is never drafted again.

**Never certified.** Accepting a draft adds the metric to its entity through
``SemanticService.put_entity`` (validated against the catalog, audited as the person who
accepted it) with ``certified: false``; saving can't certify. The owning Domain Head
certifies it afterwards like any other metric.
"""

import hashlib
import json
import logging
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final, Literal

import sqlglot
from pydantic import AwareDatetime, Field, JsonValue, NonNegativeInt, PositiveInt, ValidationError
from sqlglot import exp
from sqlglot.errors import SqlglotError

from harness.core import (
    AccessDeniedError,
    Aggregation,
    Clock,
    ConflictError,
    CoreModel,
    DimensionType,
    Entity,
    EventDraft,
    EventStore,
    FilterOp,
    HarnessError,
    Identifier,
    LlmClient,
    LlmMessage,
    LlmRequest,
    LlmResponse,
    LlmTier,
    Metric,
    MetricFilter,
    NotFoundError,
    QueryFailedError,
    QueryLogEntry,
    Scalar,
    SemanticModel,
    SourceAdapter,
    SourceUnavailableError,
    screen_text,
)
from harness.knowledge import dialect_for
from harness.semantic.service import SemanticService
from harness.skills import SkillText

log = logging.getLogger(__name__)

PURPOSE: Final = "metric_drafting"
DRAFTING_SKILL: Final = "metric-drafting"
DRAFTS_STREAM: Final = "semantic:metric-drafts"
DRAFTER: Final = "llm:metric-drafting"
EXAMPLE_MAX_CHARS: Final = 600
"""An example statement is cut to this many characters before it reaches the model or a page."""
ALIASES_KEPT: Final = 5
SYNONYMS_KEPT: Final = 5

_PLAIN: Final[dict[type[exp.Expression], Aggregation]] = {
    exp.Sum: Aggregation.SUM,
    exp.Avg: Aggregation.AVG,
    exp.Min: Aggregation.MIN,
    exp.Max: Aggregation.MAX,
}
_DISTINCT_FUNCTIONS: Final = frozenset({"uniq", "uniqexact", "uniqcombined", "uniqhll12"})
_COMPARISONS: Final[dict[type[exp.Expression], FilterOp]] = {
    exp.EQ: FilterOp.EQUALS,
    exp.NEQ: FilterOp.NOT_EQUALS,
    exp.GT: FilterOp.GT,
    exp.GTE: FilterOp.GTE,
    exp.LT: FilterOp.LT,
    exp.LTE: FilterOp.LTE,
}
_FLIPPED: Final = {
    FilterOp.GT: FilterOp.LT,
    FilterOp.GTE: FilterOp.LTE,
    FilterOp.LT: FilterOp.GT,
    FilterOp.LTE: FilterOp.GTE,
}


# ---------------------------------------------------------------------------- mining


class Definition(CoreModel):
    """What a metric computes: the part a draft takes from the log, never from the model."""

    entity: Identifier
    aggregation: Aggregation
    column: str | None = None
    filters: tuple[MetricFilter, ...] = ()

    @property
    def key(self) -> str:
        """Stable id of the definition: the same aggregate always drafts the same id."""
        body = json.dumps(self.model_dump(mode="json"), sort_keys=True)
        return hashlib.sha256(body.encode()).hexdigest()[:16]

    def matches(self, metric: Metric) -> bool:
        return (
            metric.aggregation is self.aggregation
            and metric.column == self.column
            and _filter_set(metric.filters) == _filter_set(self.filters)
        )

    def text(self) -> str:
        """``sum(gross_amount) where status = delivered``: for people and the prompt."""
        inner = "*" if self.column is None else self.column
        head = (
            f"count(distinct {inner})"
            if self.aggregation is Aggregation.COUNT_DISTINCT
            else f"{self.aggregation.value}({inner})"
        )
        if not self.filters:
            return head
        return head + " where " + " and ".join(_filter_text(f) for f in self.filters)


def _filter_set(filters: Iterable[MetricFilter]) -> frozenset[tuple[str, str, tuple[str, ...]]]:
    return frozenset(
        (f.dimension, f.op.value, tuple(sorted(str(v) for v in f.values))) for f in filters
    )


def _filter_text(f: MetricFilter) -> str:
    values = ", ".join(str(v) for v in f.values)
    return f"{f.dimension} {f.op.value} {values}".strip()


class Candidate(CoreModel):
    """An aggregate the log keeps computing that no metric of its entity defines."""

    definition: Definition
    statements: PositiveInt
    users: NonNegativeInt
    last_seen: AwareDatetime
    aliases: tuple[str, ...] = ()
    """What people called it in their queries (``AS revenue``), most used first."""
    example: str = ""


class Mined(CoreModel):
    candidates: tuple[Candidate, ...] = ()
    statements: NonNegativeInt = 0
    unparsed: NonNegativeInt = 0
    observations: NonNegativeInt = 0
    known: NonNegativeInt = 0
    """Observations some metric already defines."""
    unmapped: NonNegativeInt = 0
    """Aggregates with a condition that isn't a filter on a dimension: left out."""
    rare: NonNegativeInt = 0
    """Definitions seen in fewer statements than the minimum."""


class _Tally:
    def __init__(self) -> None:
        self.statements = 0
        self.users: set[str] = set()
        self.last_seen: datetime | None = None
        self.aliases: Counter[str] = Counter()
        self.example = ""


class _Tables:
    """Entity per table of one source: ``namespace.name``, or a bare name when unique."""

    def __init__(self, entities: Sequence[Entity]) -> None:
        self._qualified = {e.table.lower(): e for e in entities}
        by_name: dict[str, list[Entity]] = defaultdict(list)
        for e in entities:
            by_name[e.table.split(".", 1)[1].lower()].append(e)
        self._bare = {name: found[0] for name, found in by_name.items() if len(found) == 1}

    def entity(self, table: exp.Table) -> Entity | None:
        if not table.name:
            return None
        if table.db:
            return self._qualified.get(f"{table.db}.{table.name}".lower())
        return self._bare.get(table.name.lower())


def mine(
    entries: Sequence[QueryLogEntry],
    model: SemanticModel,
    source_id: str,
    engine: str,
    *,
    min_statements: PositiveInt,
) -> Mined:
    """Candidates from one source's query log, most statements first."""
    entities = [e for e in model.entities if e.source == source_id]
    tables = _Tables(entities)
    dialect = dialect_for(engine)
    tallies: dict[str, tuple[Definition, _Tally]] = {}
    counts: Counter[str] = Counter()
    for entry in entries:
        counts["statements"] += 1
        try:
            parsed = [s for s in sqlglot.parse(entry.statement, read=dialect) if s is not None]
        except SqlglotError:
            counts["unparsed"] += 1
            continue
        seen: set[str] = set()  # one statement counts once per definition
        for statement in parsed:
            for select in statement.find_all(exp.Select):
                for definition, alias in _observations(select, tables, counts):
                    counts["observations"] += 1
                    entity = model.entity(definition.entity)
                    if entity is not None and any(definition.matches(m) for m in entity.metrics):
                        counts["known"] += 1
                        continue
                    key = definition.key
                    _, tally = tallies.setdefault(key, (definition, _Tally()))
                    if alias:
                        tally.aliases[alias] += 1
                    if key in seen:
                        continue
                    seen.add(key)
                    tally.statements += 1
                    if entry.user:
                        tally.users.add(entry.user)
                    if tally.last_seen is None or entry.executed_at > tally.last_seen:
                        tally.last_seen = entry.executed_at
                        tally.example = _example(entry.statement)
    candidates = []
    for definition, tally in tallies.values():
        if tally.statements < min_statements or tally.last_seen is None:
            counts["rare"] += 1
            continue
        candidates.append(
            Candidate(
                definition=definition,
                statements=tally.statements,
                users=len(tally.users),
                last_seen=tally.last_seen,
                aliases=tuple(a for a, _ in tally.aliases.most_common(ALIASES_KEPT)),
                example=tally.example,
            )
        )
    candidates.sort(key=lambda c: (-c.statements, -c.users, c.definition.entity, c.definition.key))
    return Mined(
        candidates=tuple(candidates),
        statements=counts["statements"],
        unparsed=counts["unparsed"],
        observations=counts["observations"],
        known=counts["known"],
        unmapped=counts["unmapped"],
        rare=counts["rare"],
    )


def _example(statement: str) -> str:
    """One line, cut short, screened: log statements carry data values (P10.6)."""
    flat = " ".join(statement.split())
    if len(flat) > EXAMPLE_MAX_CHARS:
        flat = flat[: EXAMPLE_MAX_CHARS - 1] + "…"
    return screen_text(flat) or ""


def _observations(
    select: exp.Select, tables: _Tables, counts: Counter[str]
) -> list[tuple[Definition, str | None]]:
    scope: dict[str, Entity] = {}
    for table in select.find_all(exp.Table):
        if table.find_ancestor(exp.Select) is not select:
            continue  # a subquery's table: not this select's scope
        entity = tables.entity(table)
        if entity is not None:
            scope[table.alias_or_name.lower()] = entity
    if not scope:
        return []
    found = []
    for projection in select.expressions:
        alias = projection.alias if isinstance(projection, exp.Alias) else None
        node = projection.this if isinstance(projection, exp.Alias) else projection
        read = _aggregate(node)
        if read is None:
            continue
        aggregation, column = read
        entity = _owner(column, scope) if column is not None else _only(scope)
        if entity is None:
            continue
        filters = _filters(select.args.get("where"), entity, scope)
        if filters is None:
            counts["unmapped"] += 1
            continue
        found.append(
            (
                Definition(
                    entity=entity.name,
                    aggregation=aggregation,
                    column=column.name if column is not None else None,
                    filters=filters,
                ),
                alias.lower() if alias else None,
            )
        )
    return found


def _aggregate(node: exp.Expression) -> tuple[Aggregation, exp.Column | None] | None:
    """A plain aggregate over one bare column (or ``count(*)``); None for anything else."""
    if isinstance(node, exp.Count):
        inner = node.this
        if inner is None or isinstance(inner, exp.Star):
            return Aggregation.COUNT, None
        if isinstance(inner, exp.Distinct):
            parts = inner.expressions
            if len(parts) == 1 and isinstance(parts[0], exp.Column):
                return Aggregation.COUNT_DISTINCT, parts[0]
            return None
        return None  # count(column) counts non-nulls: not the same as a row count
    for kind, aggregation in _PLAIN.items():
        if isinstance(node, kind) and isinstance(node.this, exp.Column):
            return aggregation, node.this
    if isinstance(node, (exp.Anonymous, exp.AnonymousAggFunc)):
        name = str(node.this).lower()
        parts = node.expressions
        if name in _DISTINCT_FUNCTIONS and len(parts) == 1 and isinstance(parts[0], exp.Column):
            return Aggregation.COUNT_DISTINCT, parts[0]
    return None


def _only(scope: Mapping[str, Entity]) -> Entity | None:
    owners = {e.name: e for e in scope.values()}
    return next(iter(owners.values())) if len(owners) == 1 else None


def _owner(column: exp.Column, scope: Mapping[str, Entity]) -> Entity | None:
    if column.table:
        return scope.get(column.table.lower())
    return _only(scope)  # unqualified: only when one entity is in scope


def _filters(
    where: exp.Where | None, entity: Entity, scope: Mapping[str, Entity]
) -> tuple[MetricFilter, ...] | None:
    """The ``WHERE`` conditions on ``entity`` as metric filters; None when one can't be."""
    if where is None:
        return ()
    by_column = {d.column.lower(): d for d in entity.dimensions}
    filters: list[MetricFilter] = []
    for condition in _conjuncts(where.this):
        columns = list(condition.find_all(exp.Column))
        owners = {_owner(c, scope) for c in columns}
        if any(o is None or o.name != entity.name for o in owners):
            return None  # about another table of a join (or one unknown): it changes the rows
        dimension_column = columns[0] if len(columns) == 1 else None
        dimension = (
            by_column.get(dimension_column.name.lower()) if dimension_column is not None else None
        )
        if dimension is not None and dimension.type is DimensionType.TIME:
            continue  # a time window, not part of what is counted
        mapped = _filter(condition, dimension.name) if dimension is not None else None
        if mapped is None:
            return None
        filters.append(mapped)
    return tuple(sorted(filters, key=lambda f: (f.dimension, f.op.value, str(f.values))))


def _conjuncts(node: exp.Expr) -> list[exp.Expr]:
    if isinstance(node, exp.Paren):
        return _conjuncts(node.this)
    if isinstance(node, exp.And):
        return _conjuncts(node.left) + _conjuncts(node.right)
    return [node]


def _literal(node: exp.Expr) -> Scalar | None:
    if isinstance(node, exp.Boolean):
        return bool(node.this)
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal):
        value = _literal(node.this)
        return -value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    if not isinstance(node, exp.Literal):
        return None
    if node.is_string:
        return str(node.this)
    text = str(node.this)
    try:
        return int(text)
    except ValueError:
        try:
            return float(text)
        except ValueError:
            return None


def _filter(condition: exp.Expr, dimension: str) -> MetricFilter | None:
    negated = isinstance(condition, exp.Not)
    inner = condition.this if negated else condition
    if isinstance(inner, exp.Paren):
        inner = inner.this
    if isinstance(inner, exp.In) and isinstance(inner.this, exp.Column):
        read = [_literal(v) for v in inner.expressions]
        values = [v for v in read if v is not None]
        if not values or len(values) != len(read):
            return None
        op = FilterOp.NOT_IN if negated else FilterOp.IN
        return _made(dimension, op, tuple(values))
    if negated:
        return None
    for kind, op in _COMPARISONS.items():
        if not isinstance(inner, kind):
            continue
        if not isinstance(inner, exp.Binary):
            return None
        left, right = inner.left, inner.right
        if isinstance(right, exp.Column):  # 'x' = col: the column on the left
            left, right = right, left
            op = _FLIPPED.get(op, op)
        value = _literal(right)
        if not isinstance(left, exp.Column) or value is None:
            return None
        return _made(dimension, op, (value,))
    return None


def _made(dimension: str, op: FilterOp, values: tuple[Scalar, ...]) -> MetricFilter | None:
    try:
        return MetricFilter(dimension=dimension, op=op, values=values)
    except ValidationError:
        return None


# ---------------------------------------------------------------------------- drafting


class Proposed(CoreModel):
    """The model's answer for one candidate."""

    id: str
    keep: bool
    name: str = ""
    description: str = ""
    synonyms: tuple[str, ...] = ()
    format: Literal["number", "currency", "percent"] = "number"
    reason: str = ""


class _Answer(CoreModel):
    drafts: tuple[Proposed, ...]


RESPONSE_SCHEMA: Final[dict[str, JsonValue]] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["drafts"],
    "properties": {
        "drafts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["id", "keep", "name", "description", "synonyms", "format", "reason"],
                "properties": {
                    "id": {"type": "string"},
                    "keep": {"type": "boolean"},
                    "name": {"type": "string"},
                    "description": {"type": "string"},
                    "synonyms": {"type": "array", "items": {"type": "string"}},
                    "format": {"type": "string", "enum": ["number", "currency", "percent"]},
                    "reason": {"type": "string"},
                },
            },
        }
    },
}


class Drafted(CoreModel):
    candidate: Candidate
    metric: Metric | None
    """None: the model left it out (``reason``), or what it wrote was refused."""
    reason: str = ""


class _CutOffError(ValueError):
    """The model's answer hit ``max_tokens``: a smaller batch may fit."""


class MetricDrafter:
    """Names and describes candidates with the small model and the metric-drafting skill."""

    def __init__(
        self,
        llm: LlmClient,
        skill: SkillText,
        *,
        batch: PositiveInt,
        max_tokens: PositiveInt,
    ) -> None:
        self._llm = llm
        self._skill = skill
        self._batch = batch
        self._max_tokens = max_tokens

    @property
    def skill(self) -> str:
        return self._skill.ref

    def prompt(self, candidates: Sequence[Candidate], model: SemanticModel) -> str:
        entities: dict[str, dict[str, JsonValue]] = {}
        items: list[JsonValue] = []
        for c in candidates:
            d = c.definition
            entity = model.entity(d.entity)
            if entity is not None and d.entity not in entities:
                entities[d.entity] = {
                    "description": screen_text(entity.description),
                    "domain": entity.domain,
                    "table": entity.table,
                    "metrics": [m.name for m in entity.metrics],
                    "dimensions": [
                        {"name": dim.name, "column": dim.column, "type": dim.type.value}
                        for dim in entity.dimensions
                    ],
                }
            items.append(
                {
                    "id": d.key,
                    "entity": d.entity,
                    "computes": d.text(),
                    "aggregation": d.aggregation.value,
                    "column": d.column,
                    "filters": [f.model_dump(mode="json") for f in d.filters],
                    "statements": c.statements,
                    "users": c.users,
                    "aliases": list(c.aliases),
                    "example": c.example,
                }
            )
        return json.dumps(
            {"entities": entities, "candidates": items}, ensure_ascii=False, sort_keys=True
        )

    async def draft(self, candidates: Sequence[Candidate], model: SemanticModel) -> list[Drafted]:
        """A draft (or why not) per candidate; a failed call drafts nothing for its batch.

        An answer cut off at ``max_tokens`` is asked again in two halves, down to one candidate
        a call, so a batch too big for the limit costs extra calls, not the whole run."""
        out: list[Drafted] = []
        taken: dict[str, set[str]] = defaultdict(set)
        pending = [candidates[i : i + self._batch] for i in range(0, len(candidates), self._batch)]
        while pending:
            batch = pending.pop(0)
            try:
                answer = await self._call(batch, model)
            except _CutOffError as exc:
                if len(batch) > 1:
                    half = (len(batch) + 1) // 2
                    log.info("drafting answer cut off for %d candidates: splitting", len(batch))
                    pending[:0] = [batch[:half], batch[half:]]
                    continue
                log.warning("metric drafting failed for 1 candidate: %s", exc)
                out.append(Drafted(candidate=batch[0], metric=None, reason="failed"))
                continue
            except (HarnessError, ValidationError, ValueError) as exc:
                log.warning("metric drafting failed for %d candidate(s): %s", len(batch), exc)
                out += [Drafted(candidate=c, metric=None, reason="failed") for c in batch]
                continue
            by_id = {p.id: p for p in answer.drafts}
            for c in batch:
                proposed = by_id.get(c.definition.key)
                out.append(self._checked(c, proposed, model, taken))
        return out

    async def _call(self, batch: Sequence[Candidate], model: SemanticModel) -> _Answer:
        request = LlmRequest(
            tier=LlmTier.SMALL,
            purpose=PURPOSE,
            system=self._skill.instructions,
            messages=(LlmMessage(role="user", content=self.prompt(batch, model)),),
            max_tokens=self._max_tokens,
            response_schema=RESPONSE_SCHEMA,
        )
        response = await self._llm.complete(request)
        return self._parse(response)

    @staticmethod
    def _parse(response: LlmResponse) -> _Answer:
        if response.stop_reason == "max_tokens":
            raise _CutOffError("unusable response: stop reason max_tokens")
        if response.stop_reason not in {"end_turn", "stop_sequence"}:
            raise ValueError(f"unusable response: stop reason {response.stop_reason}")
        return _Answer.model_validate_json(response.text)

    @staticmethod
    def _checked(
        candidate: Candidate,
        proposed: Proposed | None,
        model: SemanticModel,
        taken: dict[str, set[str]],
    ) -> Drafted:
        d = candidate.definition
        if proposed is None:
            return Drafted(candidate=candidate, metric=None, reason="missing")
        if not proposed.keep:
            return Drafted(candidate=candidate, metric=None, reason=proposed.reason or "left out")
        entity = model.entity(d.entity)
        members = (
            {m.name for m in entity.metrics} | {x.name for x in entity.dimensions}
            if entity is not None
            else set()
        )
        name = proposed.name.strip()
        if name in members or name in taken[d.entity]:
            return Drafted(candidate=candidate, metric=None, reason=f"name {name!r} is taken")
        try:
            metric = Metric(
                name=name,
                aggregation=d.aggregation,
                column=d.column,
                filters=d.filters,
                description=proposed.description.strip(),
                synonyms=tuple(dict.fromkeys(s.strip() for s in proposed.synonyms if s.strip()))[
                    :SYNONYMS_KEPT
                ],
                format=proposed.format,
                certified=False,
            )
        except ValidationError:
            return Drafted(candidate=candidate, metric=None, reason=f"name {name!r} is invalid")
        taken[d.entity].add(name)
        return Drafted(candidate=candidate, metric=metric)


# ---------------------------------------------------------------------------- the book


class DraftStatus(StrEnum):
    OPEN = "open"
    ACCEPTED = "accepted"
    DISMISSED = "dismissed"


class MetricDraft(CoreModel):
    id: str
    entity: Identifier
    metric: Metric
    """As drafted: never certified."""
    computes: str
    statements: PositiveInt
    users: NonNegativeInt
    last_seen: AwareDatetime
    aliases: tuple[str, ...] = ()
    example: str = ""
    source: Identifier
    skill: str
    drafted_at: AwareDatetime
    status: DraftStatus = DraftStatus.OPEN
    decided_by: str | None = None
    decided_at: AwareDatetime | None = None
    note: str = ""
    accepted_as: Identifier | None = None
    """The metric's name in the model, when accepted (the person may rename it)."""


class DraftRun(CoreModel):
    source: Identifier
    statements: NonNegativeInt
    unparsed: NonNegativeInt
    known: NonNegativeInt
    unmapped: NonNegativeInt
    candidates: NonNegativeInt
    drafted: tuple[str, ...] = ()
    """Ids of new drafts."""
    refreshed: NonNegativeInt = 0
    """Drafts already in the book whose counts were brought up to date."""
    left_out: dict[str, str] = Field(default_factory=dict)
    """Candidate id -> why no draft (the model left it out, a taken name, validation)."""
    deferred: NonNegativeInt = 0
    """Candidates past METRIC_DRAFT_MAX_NEW, drafted on a later run."""
    skipped: str | None = None
    """Why nothing was read (the source keeps no query log)."""


class DraftBook:
    """Drafts as events on ``semantic:metric-drafts``."""

    def __init__(self, events: EventStore, clock: Clock) -> None:
        self._events = events
        self._clock = clock

    async def all(self) -> dict[str, MetricDraft]:
        drafts: dict[str, MetricDraft] = {}
        for event in await self._events.read(DRAFTS_STREAM):
            kind = event.type.removeprefix("metric_draft.")
            payload = event.payload
            if kind == "drafted":
                draft = MetricDraft.model_validate(payload["draft"])
                drafts.setdefault(draft.id, draft)
                continue
            current = drafts.get(str(payload.get("id")))
            if current is None:
                continue
            if kind == "observed":
                drafts[current.id] = current.model_copy(
                    update={
                        "statements": payload["statements"],
                        "users": payload["users"],
                        "last_seen": datetime.fromisoformat(str(payload["last_seen"])),
                    }
                )
            elif kind in ("accepted", "dismissed"):
                drafts[current.id] = current.model_copy(
                    update={
                        "status": DraftStatus(kind),
                        "decided_by": event.actor_id,
                        "decided_at": event.occurred_at,
                        "note": str(payload.get("note", "")),
                        "accepted_as": payload.get("metric"),
                    }
                )
        return drafts

    async def get(self, draft_id: str) -> MetricDraft:
        found = (await self.all()).get(draft_id)
        if found is None:
            raise NotFoundError(f"no metric draft {draft_id}")
        return found

    async def record(self, actor: str, kind: str, payload: dict[str, JsonValue]) -> None:
        await self._events.append(
            DRAFTS_STREAM,
            [
                EventDraft(
                    type=f"metric_draft.{kind}",
                    actor_id=actor,
                    occurred_at=self._clock.now(),
                    payload=payload,
                )
            ],
        )


class DraftingService:
    """Reads a source's query log, drafts what's new, and takes people's decisions."""

    def __init__(
        self,
        semantic: SemanticService,
        book: DraftBook,
        drafter: MetricDrafter,
        clock: Clock,
        *,
        lookback: timedelta,
        log_limit: PositiveInt,
        min_statements: PositiveInt,
        max_new: PositiveInt,
    ) -> None:
        self._semantic = semantic
        self._book = book
        self._drafter = drafter
        self._clock = clock
        self._lookback = lookback
        self._log_limit = log_limit
        self._min_statements = min_statements
        self._max_new = max_new

    @property
    def book(self) -> DraftBook:
        return self._book

    async def run(self, source_id: str, adapter: SourceAdapter) -> DraftRun:
        try:
            entries = await adapter.read_query_log(
                self._clock.now() - self._lookback, self._log_limit
            )
        except AccessDeniedError, QueryFailedError, SourceUnavailableError, NotImplementedError:
            return _empty(source_id, "the source's query log can't be read")
        model = await self._semantic.model()
        mined = mine(entries, model, source_id, adapter.engine, min_statements=self._min_statements)
        book = await self._book.all()
        refreshed = 0
        fresh: list[Candidate] = []
        for c in mined.candidates:
            known = book.get(c.definition.key)
            if known is None:
                fresh.append(c)
            elif (known.statements, known.users, known.last_seen) != (
                c.statements,
                c.users,
                c.last_seen,
            ):
                await self._book.record(
                    DRAFTER,
                    "observed",
                    {
                        "id": known.id,
                        "statements": c.statements,
                        "users": c.users,
                        "last_seen": c.last_seen.isoformat(),
                    },
                )
                refreshed += 1
        now = fresh[: self._max_new]
        drafted: list[str] = []
        left_out: dict[str, str] = {}
        for result in await self._drafter.draft(now, model):
            key = result.candidate.definition.key
            if result.metric is None:
                left_out[key] = result.reason
                continue
            reason = await self._refused(result.candidate.definition.entity, result.metric)
            if reason:
                left_out[key] = reason
                continue
            draft = _draft(result, result.metric, source_id, self._drafter.skill, self._clock.now())
            await self._book.record(DRAFTER, "drafted", {"draft": draft.model_dump(mode="json")})
            drafted.append(key)
        return DraftRun(
            source=source_id,
            statements=mined.statements,
            unparsed=mined.unparsed,
            known=mined.known,
            unmapped=mined.unmapped,
            candidates=len(mined.candidates),
            drafted=tuple(drafted),
            refreshed=refreshed,
            left_out=left_out,
            deferred=len(fresh) - len(now),
        )

    async def _refused(self, entity_name: str, metric: Metric) -> str:
        """Why the model with this metric added wouldn't validate; empty when it would."""
        try:
            entity = await self._semantic.entity(entity_name)
        except HarnessError as exc:
            return str(exc)
        added = entity.model_copy(update={"metrics": (*entity.metrics, metric)})
        problems = await self._semantic.check_entity(added)
        return "; ".join(p.message for p in problems)

    async def list(self, status: DraftStatus | None = None) -> list[MetricDraft]:
        drafts = (await self._book.all()).values()
        chosen = [d for d in drafts if status is None or d.status is status]
        return sorted(chosen, key=lambda d: (-d.statements, d.entity, d.metric.name))

    async def accept(
        self, draft_id: str, *, actor: str, name: str | None = None, note: str = ""
    ) -> Metric:
        """Add the drafted metric to its entity, uncertified, as ``actor``: validated and
        audited like any save. ``name`` renames it."""
        draft = await self._open(draft_id)
        entity = await self._semantic.entity(draft.entity)
        metric = draft.metric.model_copy(update={"certified": False})
        if name:
            metric = Metric.model_validate(metric.model_dump() | {"name": name})
        if entity.metric(metric.name) is not None or any(
            d.name == metric.name for d in entity.dimensions
        ):
            raise ConflictError(f"{entity.name} already has a member named {metric.name}")
        saved = entity.model_copy(update={"metrics": (*entity.metrics, metric)})
        why = note or f"drafted from the {draft.source} query log ({draft.statements} statements)"
        await self._semantic.put_entity(saved, actor=actor, note=why)
        await self._book.record(
            actor, "accepted", {"id": draft.id, "metric": metric.name, "note": note}
        )
        return metric

    async def dismiss(self, draft_id: str, *, actor: str, note: str = "") -> MetricDraft:
        draft = await self._open(draft_id)
        await self._book.record(actor, "dismissed", {"id": draft.id, "note": note})
        return await self._book.get(draft_id)

    async def _open(self, draft_id: str) -> MetricDraft:
        draft = await self._book.get(draft_id)
        if draft.status is not DraftStatus.OPEN:
            raise ConflictError(f"metric draft {draft_id} was already {draft.status.value}")
        return draft


def _draft(
    result: Drafted, metric: Metric, source_id: str, skill: str, now: datetime
) -> MetricDraft:
    c = result.candidate
    return MetricDraft(
        id=c.definition.key,
        entity=c.definition.entity,
        metric=metric,
        computes=c.definition.text(),
        statements=c.statements,
        users=c.users,
        last_seen=c.last_seen,
        aliases=c.aliases,
        example=c.example,
        source=source_id,
        skill=skill,
        drafted_at=now,
    )


def _empty(source_id: str, why: str) -> DraftRun:
    return DraftRun(
        source=source_id,
        statements=0,
        unparsed=0,
        known=0,
        unmapped=0,
        candidates=0,
        skipped=why,
    )


__all__ = [
    "DRAFTER",
    "DRAFTING_SKILL",
    "DRAFTS_STREAM",
    "PURPOSE",
    "Candidate",
    "Definition",
    "DraftBook",
    "DraftRun",
    "DraftStatus",
    "DraftingService",
    "MetricDraft",
    "MetricDrafter",
    "Mined",
    "mine",
]
