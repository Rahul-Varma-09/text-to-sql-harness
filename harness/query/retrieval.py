"""Hierarchical retrieval (P3.3): what IR generation sees of the semantic model for a question.

Search goes from broad to narrow over the cards (P2.8): domains, then entities and members
both across the model and within the top domains, then values the question names (P2.9). A
member or value found pulls in its entity, so a miss at a broader level doesn't lose it.
When no retrieved entity can be asked from (none reaches the others through joins), the
entity that does is added as a bridge.

The result is rendered as compact text, one line per entity and member, with a token budget
per stage (``RETRIEVAL_BUDGET_*``) whose sum never exceeds ``RETRIEVAL_TOKEN_BUDGET``. Items
are added best first; one that doesn't fit is left out and counted in ``dropped``."""

import asyncio
import math
import re
from collections.abc import Callable, Iterable, Sequence
from enum import StrEnum
from typing import Final

from harness.config import RetrievalSettings
from harness.core import (
    CoreModel,
    Dimension,
    Entity,
    Metric,
    Principal,
    QueryIR,
    SemanticModel,
)
from harness.knowledge import KnownValues, ValueIndex
from harness.observability import Tracer
from harness.query.joins import JoinPlan, join_plan, reach
from harness.semantic import CardHit, CardIndex, CardKind, CardLevel


class Stage(StrEnum):
    DOMAINS = "domains"
    ENTITIES = "entities"
    MEMBERS = "members"
    VALUES = "values"
    JOINS = "joins"


class ValueHint(CoreModel):
    value: str
    dimension: str
    """``entity.dimension`` whose column holds the value."""


class Retrieval(CoreModel):
    question: str
    domains: tuple[str, ...]
    entities: tuple[str, ...]
    """Rendered entities, best first."""
    members: tuple[str, ...]
    """Rendered member refs, in the order they were added (best first)."""
    values: tuple[ValueHint, ...]
    joins: JoinPlan
    bridges: tuple[str, ...]
    """Entities added only so the others can be joined."""
    unmodelled: tuple[str, ...]
    """Catalog tables that matched but are not in the semantic model (``source.db.table``)."""
    tokens: dict[str, int]
    """Estimated tokens per stage; each within its budget."""
    dropped: dict[str, int]
    """Items per stage left out to stay within budget."""
    text: str

    @property
    def total_tokens(self) -> int:
        return sum(self.tokens.values())


class _Budget:
    """Lines for one stage, kept while they fit."""

    def __init__(self, limit: int, estimate: Callable[[str], int]) -> None:
        self.limit, self.used, self.dropped = limit, 0, 0
        self._estimate = estimate

    def fits(self, line: str) -> bool:
        cost = self._estimate(line)
        if self.used + cost > self.limit:
            self.dropped += 1
            return False
        self.used += cost
        return True


_DESCRIPTION_CHARS: Final = 160


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= _DESCRIPTION_CHARS else text[: _DESCRIPTION_CHARS - 1] + "…"


def _also(terms: Iterable[str]) -> str:
    listed = ", ".join(dict.fromkeys(terms))
    return f" Also: {listed}." if listed else ""


def _metric_line(entity: Entity, metric: Metric, terms: Sequence[str]) -> str:
    what = metric.column or "rows"
    how = f"{metric.aggregation.value}({what})"
    if metric.filters:
        how += " where " + " and ".join(
            f"{f.dimension} {f.op.value} {', '.join(str(v) for v in f.values)}".rstrip()
            for f in metric.filters
        )
    tags = [how, metric.format, *(["certified"] if metric.certified else [])]
    description = f" {_short(metric.description)}" if metric.description else ""
    return (
        f"- {entity.name}.{metric.name} [metric: {', '.join(tags)}]{description}"
        f"{_also([*metric.synonyms, *terms])}"
    )


MAX_SHOWN_VALUES: Final = 12
"""Most values listed on a dimension's line."""


def _values(known: KnownValues) -> str:
    """`` Values: a, b, c.`` when the list is complete, `` Values include: a, b, ….``
    when it isn't (or is too long to list), so the model knows whether others exist."""
    if not known.values:
        return ""
    shown = known.values[:MAX_SHOWN_VALUES]
    if known.complete and len(shown) == len(known.values):
        return f" Values: {', '.join(shown)}."
    return f" Values include: {', '.join(shown)}, …."


def _dimension_line(
    entity: Entity, dimension: Dimension, terms: Sequence[str], known: KnownValues | None = None
) -> str:
    description = f" {_short(dimension.description)}" if dimension.description else ""
    return (
        f"- {entity.name}.{dimension.name} [dimension: {dimension.type.value}]{description}"
        f"{_also([*dimension.synonyms, *terms])}{_values(known) if known else ''}"
    )


def _entity_line(entity: Entity, terms: Sequence[str], *, describe: bool) -> str:
    description = f" {_short(entity.description)}" if describe and entity.description else ""
    return (
        f"## {entity.name} (domain {entity.domain}){description}{_also([*entity.synonyms, *terms])}"
    )


class Retriever:
    def __init__(
        self,
        cards: CardIndex,
        values: ValueIndex | None,
        settings: RetrievalSettings,
        *,
        tracer: Tracer | None = None,
    ) -> None:
        self._cards = cards
        self._values = values
        self._settings = settings
        self._tracer = tracer or Tracer("query")

    def estimate(self, line: str) -> int:
        """Tokens for one rendered line, its newline included; rounding up per line makes
        the sum over lines an upper bound for the whole text."""
        return math.ceil((len(line) + 1) / self._settings.chars_per_token)

    async def retrieve(
        self,
        question: str,
        model: SemanticModel,
        *,
        previous: QueryIR | None = None,
        list_values: bool = False,
        principal: Principal | None = None,
        session_id: str | None = None,
    ) -> Retrieval:
        """``previous`` is the query a follow-up builds on: its members count as named
        outright, since "only the cancelled ones" or "what about Jaipur?" says nothing about
        what it changes, and the follow-up can only be read against them. ``list_values``
        adds each low-cardinality dimension's values to its line; only for a principal who
        may see every row, since the lists come from whole-table profiles."""
        s = self._settings

        # ---- domains
        with self._tracer.stage(
            "retrieval.domains", principal=principal, session_id=session_id
        ) as span:
            domain_hits = await self._search(question, s.top_domains, level=CardLevel.DOMAIN)
            domains = [h.ref for h in domain_hits]
            span.set_attribute("t2s.retrieval.hits", len(domains))

        # ---- entities and members, across the model and within the top domains
        with self._tracer.stage(
            "retrieval.cards", principal=principal, session_id=session_id
        ) as span:
            scopes: list[str | None] = [None, *domains]
            entity_lists, member_lists = await asyncio.gather(
                asyncio.gather(
                    *(self._search(question, s.top_k, CardLevel.ENTITY, d) for d in scopes)
                ),
                asyncio.gather(
                    *(self._search(question, s.top_k, CardLevel.MEMBER, d) for d in scopes)
                ),
            )
            entity_scores: dict[str, float] = {}
            unmodelled: dict[str, float] = {}
            member_scores: dict[str, float] = {}
            for hits in entity_lists:
                for rank, hit in enumerate(hits):
                    if hit.kind is CardKind.TABLE:
                        _fuse(unmodelled, hit.ref, rank)
                    elif model.entity(hit.ref) is not None:
                        _fuse(entity_scores, hit.ref, rank)
            for hits in member_lists:
                owners: set[str] = set()
                for rank, hit in enumerate(h for h in hits if model.resolve(h.ref) is not None):
                    _fuse(member_scores, hit.ref, rank)
                    owner = hit.ref.split(".", 1)[0]
                    if owner not in owners:  # an entity counts once per list, at its best rank
                        owners.add(owner)
                        _fuse(entity_scores, owner, rank)
            span.set_attribute("t2s.retrieval.hits", len(entity_scores) + len(member_scores))

        carried = [r for r in previous_members(previous) if model.resolve(r) is not None]
        named: list[str] = []  # entities the question (or the query it follows) names
        curated = set(model.vocabulary.terms.values())
        shared_by = member_owners(model)
        for ref in mentioned(model, question):
            owner = ref.split(".", 1)[0]
            if "." not in ref or ref in curated:  # an entity's name, or a curated term
                _fuse(entity_scores, owner, 0)  # named outright: a top hit, always shown
                named.append(owner)
                if "." in ref:
                    _fuse(member_scores, ref, 0)
                continue
            _fuse(member_scores, ref, 0)  # first among its entity's members if shown
            if names_its_entity(model, ref, shared_by):  # a vote for its entity, as a search's
                _fuse(entity_scores, owner, 0)  # top hit is; "city" or "time" says nothing
        for ref in carried:  # what the follow-up builds on stays in view
            if "." in ref:
                _fuse(member_scores, ref, 0)
            _fuse(entity_scores, ref.split(".", 1)[0], 0)
            named.append(ref.split(".", 1)[0])

        # ---- values the question names
        with self._tracer.stage(
            "retrieval.values", principal=principal, session_id=session_id
        ) as span:
            values: list[ValueHint] = []
            if self._values is not None:
                matches = await self._values.resolve(
                    question, top_k=s.value_top_k, entities=entity_scores, modelled_only=True
                )
                for match in matches:
                    if match.exact and match.dimension and model.resolve(match.dimension):
                        hint = ValueHint(value=match.value, dimension=match.dimension)
                        if hint not in values:
                            values.append(hint)
                        _fuse(entity_scores, match.entity, 0)  # named outright: a top hit
            span.set_attribute("t2s.retrieval.hits", len(values))

        # a named entity is always shown: searched entities collect a vote per search scope
        # and outranked it ("by FC" lost fulfilment_centres to fc_scorecards and fc_mappings)
        by_score = sorted(entity_scores, key=lambda e: (-entity_scores[e], e))
        first = [e for e in by_score if e in named]
        # and at least one searched entity beside them, so naming never crowds search out
        ranked = list(dict.fromkeys([*first, *by_score]))[: max(s.max_entities, len(first) + 1)]
        bridges = [b for b in _bridges(model, ranked[:2]) if b not in ranked]
        return self._render(
            question,
            model,
            domains=domains,
            entities=[*ranked, *bridges],
            bridges=bridges,
            member_scores=member_scores,
            values=values,
            unmodelled=sorted(unmodelled, key=lambda t: (-unmodelled[t], t))[: s.max_entities],
            list_values=list_values,
            principal=principal,
            session_id=session_id,
        )

    async def _search(
        self, question: str, top_k: int, level: CardLevel, domain: str | None = None
    ) -> list[CardHit]:
        hits = await self._cards.search(
            search_text(question), top_k=top_k, level=level, domain=domain
        )
        return [h for h in hits if h.score > 0]

    def _render(
        self,
        question: str,
        model: SemanticModel,
        *,
        domains: Sequence[str],
        entities: Sequence[str],
        bridges: Sequence[str],
        member_scores: dict[str, float],
        values: Sequence[ValueHint],
        unmodelled: Sequence[str],
        list_values: bool,
        principal: Principal | None,
        session_id: str | None,
    ) -> Retrieval:
        s = self._settings
        terms: dict[str, list[str]] = {}
        for term, target in model.vocabulary.terms.items():
            terms.setdefault(target, []).append(term)

        with self._tracer.stage(
            "retrieval.render", principal=principal, session_id=session_id
        ) as span:
            budgets = {
                Stage.DOMAINS: _Budget(s.budget_domains, self.estimate),
                Stage.ENTITIES: _Budget(s.budget_entities, self.estimate),
                Stage.MEMBERS: _Budget(s.budget_members, self.estimate),
                Stage.VALUES: _Budget(s.budget_values, self.estimate),
                Stage.JOINS: _Budget(s.budget_joins, self.estimate),
            }
            sections: list[str] = []

            # domains: one line, as many names as fit
            shown_domains = list(domains)
            while shown_domains and not budgets[Stage.DOMAINS].fits(
                line := f"Domains: {', '.join(shown_domains)}"
            ):
                shown_domains.pop()
            if shown_domains:
                sections.append(line)
            budgets[Stage.DOMAINS].dropped = len(domains) - len(shown_domains)

            # entities: a header each (without its description when that doesn't fit)
            headers: dict[str, str] = {}
            entity_budget = budgets[Stage.ENTITIES]
            for name in entities:
                entity = model.entity(name)
                if entity is None:
                    continue
                full = _entity_line(entity, terms.get(name, []), describe=True)
                bare = _entity_line(entity, terms.get(name, []), describe=False)
                if entity_budget.fits(full):
                    headers[name] = full
                elif (
                    full != bare and entity_budget.used + self.estimate(bare) <= entity_budget.limit
                ):
                    entity_budget.dropped -= 1  # counted by fits(); the entity is still shown
                    entity_budget.used += self.estimate(bare)
                    headers[name] = bare
            unmodelled_line = ""
            shown_tables = list(unmodelled)
            while shown_tables:
                candidate = f"Not in the semantic layer: {', '.join(shown_tables)}"
                if entity_budget.used + self.estimate(candidate) <= entity_budget.limit:
                    entity_budget.used += self.estimate(candidate)
                    unmodelled_line = candidate
                    break
                shown_tables.pop()
            entity_budget.dropped += len(unmodelled) - len(shown_tables)

            # members: searched hits first, then the rest of each shown entity's members;
            # when they don't all fit, the rest take turns across entities (``_fair_order``)
            candidates: dict[str, str] = {}
            for ref in _member_order(model, list(headers), member_scores):
                owner, member_name = ref.split(".", 1)
                entity = model.entity(owner)
                member = entity.members().get(member_name) if entity else None
                if entity is None or member is None:
                    continue
                member_terms = terms.get(ref, [])
                candidates[ref] = (
                    _metric_line(entity, member, member_terms)
                    if isinstance(member, Metric)
                    else _dimension_line(
                        entity,
                        member,
                        member_terms,
                        self._values.known_values(ref) if self._values and list_values else None,
                    )
                )
            ranked = list(candidates)
            if sum(map(self.estimate, candidates.values())) > budgets[Stage.MEMBERS].limit:
                ranked = _fair_order(model, list(headers), member_scores, set(candidates))
            lines: dict[str, dict[str, str]] = {name: {} for name in headers}
            order: list[str] = []
            for ref in ranked:
                line = candidates[ref]
                if budgets[Stage.MEMBERS].fits(line):
                    lines[ref.split(".", 1)[0]][ref] = line
                    order.append(ref)
            for name, header in headers.items():
                sections.append("\n".join([header, *lines[name].values()]))
            if unmodelled_line:
                sections.append(unmodelled_line)

            # values: only for dimensions that are shown
            shown_values: list[ValueHint] = []
            value_lines: list[str] = []
            value_budget = budgets[Stage.VALUES]
            heading = "Values named in the question:"
            usable = [v for v in values if v.dimension in order]
            value_budget.dropped = len(values) - len(usable)
            if usable and value_budget.fits(heading):
                for hint in usable:
                    if value_budget.fits(line := f'- "{hint.value}" is a {hint.dimension}'):
                        shown_values.append(hint)
                        value_lines.append(line)
                if value_lines:
                    sections.append("\n".join([heading, *value_lines]))
                else:
                    value_budget.used -= self.estimate(heading)

            # joins among the shown entities
            plan = join_plan(model, headers)
            join_budget = budgets[Stage.JOINS]
            join_lines: list[str] = []
            kept_steps = []
            heading = "Joins (from the many side to the one side):"
            if plan.steps and join_budget.fits(heading):
                for step in plan.steps:
                    keys = " and ".join(
                        f"{step.entity}.{k.column} = {step.join.to}.{k.to_column}"
                        for k in step.join.keys
                    )
                    if join_budget.fits(line := f"- {step.entity} -> {step.join.to} on {keys}"):
                        join_lines.append(line)
                        kept_steps.append(step)
                roots = ", ".join(plan.roots) if plan.roots else "none (ask about fewer entities)"
                if join_budget.fits(line := f"A question over all of these is asked from: {roots}"):
                    join_lines.append(line)
                # without this the model read "none" as: these entities never combine
                groups = "" if plan.roots else _partial_roots(model, list(headers))
                if groups and join_budget.fits(line := f"Fewer of them are asked from: {groups}"):
                    join_lines.append(line)
                sections.append("\n".join([heading, *join_lines]))
            plan = JoinPlan(roots=plan.roots, steps=tuple(kept_steps))

            text = "\n".join(sections)  # no blank lines: every character is in a budget
            tokens = {stage.value: b.used for stage, b in budgets.items()}
            dropped = {stage.value: b.dropped for stage, b in budgets.items() if b.dropped}
            span.set_attribute("t2s.retrieval.tokens", sum(tokens.values()))
            span.set_attribute("t2s.retrieval.dropped", sum(dropped.values()))
            return Retrieval(
                question=question,
                domains=tuple(shown_domains),
                entities=tuple(headers),
                members=tuple(order),
                values=tuple(shown_values),
                joins=plan,
                bridges=tuple(b for b in bridges if b in headers),
                unmodelled=tuple(shown_tables),
                tokens=tokens,
                dropped=dropped,
                text=text,
            )


_WORD = re.compile(r"[a-z0-9]+")


_PERIOD: Final = re.compile(
    r"\b(?:(?:in|for|during|over|from)\s+)?(?:the\s+)?"
    r"(?:last|this|next|previous|past|current|prior)\s+(?:\d+\s+)?"
    r"(?:days?|weeks?|fortnights?|months?|quarters?|years?)\b"
    r"|\b(?:yesterday|today|year to date|month to date|ytd|mtd|qtd)\b",
    re.IGNORECASE,
)


def search_text(question: str) -> str:
    """The question as the cards are searched with: relative periods ("last month", "this
    quarter", "past 30 days") left out. The period is applied to a time dimension anyway,
    and its words matched members named after them (``last_month``, ``last_date``), which
    then outranked the entity the question is about. The model still reads the question
    whole."""
    stripped = re.sub(r"\s+", " ", _PERIOD.sub(" ", question)).strip(" ,")
    return stripped if re.search(r"\w", stripped) else question


def _singular(word: str) -> str:
    """A plural made singular: "cities" -> "city", "customers" -> "customer"."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _words(text: str) -> tuple[str, ...]:
    """Lower-case words made singular, so "customers" matches "customer", "cities" "city"."""
    return tuple(_singular(w) for w in _WORD.findall(text.lower().replace("_", " ")))


def _contains(haystack: tuple[str, ...], needle: tuple[str, ...]) -> bool:
    n = len(needle)
    return n > 0 and any(haystack[i : i + n] == needle for i in range(len(haystack) - n + 1))


def mentioned(model: SemanticModel, question: str) -> list[str]:
    """Entities and members the question names outright, as whole words in any case or
    naming style: vocabulary terms, synonyms, and names ("payment method", "GMV",
    "dark stores"). Entity names alone count for the entity, not its members."""
    words = _words(question)
    found: list[str] = []
    for term, target in model.vocabulary.terms.items():
        if _contains(words, _words(term)) and model.resolve(target) is not None:
            found.append(target)
    for entity in model.entities:
        if any(_contains(words, _words(n)) for n in (entity.name, *entity.synonyms)):
            found.append(entity.name)
        for name, member in entity.members().items():
            if any(_contains(words, _words(n)) for n in (name, *member.synonyms)):
                found.append(f"{entity.name}.{name}")
    return list(dict.fromkeys(found))


NAMED_MEMBER_MAX_OWNERS: Final = 2
"""A member name in the question names its entity only when at most this many entities have
a member of that name: in the dev warehouse ``customer_complaint_penalty`` (2) does;
``city`` (14), ``resource_type`` (11) and ``vehicle_type`` (6) don't."""


def member_owners(model: SemanticModel) -> dict[str, int]:
    """How many entities have a member of each name."""
    owners: dict[str, int] = {}
    for entity in model.entities:
        for name in entity.members():
            owners[name] = owners.get(name, 0) + 1
    return owners


def names_its_entity(model: SemanticModel, ref: str, owners: dict[str, int]) -> bool:
    """Whether a member named in the question also names the entity it belongs to: few
    entities share its name (``NAMED_MEMBER_MAX_OWNERS``), and it is a metric ("revenue")
    or a dimension of more than one word ("payment method"). A one-word dimension ("time",
    "month", "city") is too common a word to say which entity. Either way the member itself
    is ranked first when its entity is shown."""
    if owners.get(name := ref.split(".", 1)[1], 0) > NAMED_MEMBER_MAX_OWNERS:
        return False
    return isinstance(model.resolve(ref), Metric) or len(_words(name)) > 1


def previous_members(ir: QueryIR | None) -> list[str]:
    """Every member a query uses: metrics, dimensions, filters, its time dimension, order."""
    if ir is None:
        return []
    refs = [
        *ir.metrics,
        *ir.dimensions,
        *(f.member for f in ir.filters),
        *([ir.time.dimension] if ir.time else []),
        *(o.member for o in ir.order_by),
    ]
    return list(dict.fromkeys(refs))


RRF_K: Final = 60
"""Reciprocal rank fusion constant (the usual 60): ranks from different searches combine
without comparing their scores, which differ between adapters and between levels."""


def _fuse(scores: dict[str, float], ref: str, rank: int) -> None:
    scores[ref] = scores.get(ref, 0.0) + 1 / (RRF_K + rank + 1)


def _partial_roots(model: SemanticModel, entities: Sequence[str]) -> str:
    """For entities none of which reaches all the others: each one that reaches some of
    them, with those it reaches, e.g. ``shipments (with trips); top90_shipments (with
    shipments, trips)``."""
    shown = [e for e in entities if model.entity(e) is not None]
    groups = []
    for name in shown:
        reached = [e for e in shown if e != name and e in reach(model, name)]
        if reached:
            groups.append(f"{name} (with {', '.join(reached)})")
    return "; ".join(groups)


def _bridges(model: SemanticModel, ranked: Sequence[str]) -> list[str]:
    """When no retrieved entity reaches all the others, the one entity of the model that
    does (fewest entities reached, then name), so the question can be asked from it."""
    wanted = set(ranked)
    if len(wanted) < 2 or any(wanted <= reach(model, e) for e in ranked):
        return []
    candidates = [e.name for e in model.entities if wanted <= reach(model, e.name)]
    if not candidates:
        return []
    return [min(candidates, key=lambda e: (len(reach(model, e)), e))]


def _fair_order(
    model: SemanticModel,
    entities: Sequence[str],
    scores: dict[str, float],
    candidates: set[str],
) -> list[str]:
    """The order members are kept in when they don't all fit the budget: every shown
    entity's row count first (one short line each, and ``how many ...?`` needs it), then the
    searched members by score, then tiers that the entities take turns in, in rank order:
    time dimensions (a period like "last month" needs one), join-key dimensions ("by FC"
    needs ``fc_scorecards.fccode``), certified metrics, other metrics, the rest. So a large
    first entity can't crowd out a later entity's count, its own dates (135 certified
    metrics did), or leave another entity with nothing."""
    shown = set(entities)
    searched = sorted(
        (r for r in scores if r.split(".", 1)[0] in shown and r in candidates),
        key=lambda r: (-scores[r], r),
    )
    tiers: list[list[list[str]]] = [[], [], [], [], [], []]
    for name in entities:
        entity = model.entity(name)
        if entity is None:
            continue
        keys = {k.column for j in entity.joins for k in j.keys}
        own: list[list[str]] = [[], [], [], [], [], []]
        for m in sorted(entity.metrics, key=lambda m: m.name):
            row_count = m.aggregation.value == "count" and not m.filters
            tier = 0 if row_count else 1 if m.certified else 2
            own[tier].append(f"{name}.{m.name}")
        for d in sorted(entity.dimensions, key=lambda d: d.name):
            tier = 3 if d.type.value == "time" else 4 if d.column in keys else 5
            own[tier].append(f"{name}.{d.name}")
        for turns, refs in zip(tiers, own, strict=True):
            turns.append(refs)
    counts, certified, other, times, keyed, rest = (_take_turns(tier) for tier in tiers)
    order = [*counts, *searched, *times, *keyed, *certified, *other, *rest]
    return [r for r in dict.fromkeys(order) if r in candidates]


def _take_turns(lists: Sequence[Sequence[str]]) -> list[str]:
    """``[[a1, a2], [b1]]`` -> ``[a1, b1, a2]``."""
    longest = max((len(items) for items in lists), default=0)
    return [items[i] for i in range(longest) for items in lists if i < len(items)]


def _member_order(
    model: SemanticModel, entities: Sequence[str], scores: dict[str, float]
) -> list[str]:
    """Searched members of the shown entities by score, then every other member entity by
    entity in rank order: certified metrics, other metrics, time dimensions, the rest."""
    shown = set(entities)
    searched = sorted(
        (r for r in scores if r.split(".", 1)[0] in shown), key=lambda r: (-scores[r], r)
    )
    rest: list[str] = []
    for name in entities:
        entity = model.entity(name)
        if entity is None:
            continue
        metrics = sorted(entity.metrics, key=lambda m: (not m.certified, m.name))
        dimensions = sorted(entity.dimensions, key=lambda d: (d.type.value != "time", d.name))
        rest += [f"{name}.{m.name}" for m in metrics]
        rest += [f"{name}.{d.name}" for d in dimensions]
    return list(dict.fromkeys([*searched, *rest]))
