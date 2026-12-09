"""Three-level cards (P2.8): short texts, one per thing a question can be about, indexed in
the vector store so retrieval can go from broad to narrow (P3.3).

- **Level 1, domain:** one per domain, listing its entities. Answers "which part of the
  business is this about?".
- **Level 2, entity or table:** one per semantic entity, and one per catalog table no entity
  covers yet (so a question about an unmodelled table still finds it, as a weaker lead).
- **Level 3, member:** one per dimension and metric, with its synonyms, its description and
  the vocabulary terms that point at it ("GMV" on ``orders.gross_order_value``).

Card text is written for both halves of hybrid search: identifiers are spelled out as words
("gross order value") for meaning, and the identifiers themselves stay in for exact matches.
A card's id is ``<kind>:<ref>``; its metadata carries level, kind, ref, domain, source and
whether it is certified, so searches can filter and results can be routed.

``CardIndex.rebuild`` makes the collection match the cards exactly. A stored document's id is
the card id plus a hash of its text and metadata (``metric:orders.revenue#3f2a...``), so a
rebuild embeds only cards that are new or changed (a certification changes one card, not all
of them) and deletes the ids no card has any more (an entity removed, a card's text changed).
"""

import hashlib
import json
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import IntEnum, StrEnum

from pydantic import NonNegativeInt, PositiveInt

from harness.core import (
    CatalogStore,
    CoreModel,
    Entity,
    Metric,
    Scalar,
    SearchHit,
    SemanticModel,
    SemanticStore,
    VectorDocument,
    VectorStore,
)
from harness.knowledge import (
    CatalogBrowser,
    ObjectSummary,
    Progress,
    ValueIndex,
    ValueRebuild,
    column_key,
    upsert_in_batches,
)

CARDS_COLLECTION = "cards"


class CardLevel(IntEnum):
    DOMAIN = 1
    ENTITY = 2
    MEMBER = 3


class CardKind(StrEnum):
    DOMAIN = "domain"
    ENTITY = "entity"
    TABLE = "table"
    DIMENSION = "dimension"
    METRIC = "metric"


LEVELS: Mapping[CardKind, CardLevel] = {
    CardKind.DOMAIN: CardLevel.DOMAIN,
    CardKind.ENTITY: CardLevel.ENTITY,
    CardKind.TABLE: CardLevel.ENTITY,
    CardKind.DIMENSION: CardLevel.MEMBER,
    CardKind.METRIC: CardLevel.MEMBER,
}


class Card(CoreModel):
    kind: CardKind
    ref: str
    """``operations`` (domain), ``orders`` (entity), ``dw_ch.silver.sz_route`` (table),
    ``orders.revenue`` (member)."""
    title: str
    text: str
    domain: str = ""
    """Empty for tables no entity covers: they belong to no domain yet."""
    source: str = ""
    certified: bool = False

    @property
    def id(self) -> str:
        return f"{self.kind.value}:{self.ref}"

    @property
    def level(self) -> CardLevel:
        return LEVELS[self.kind]

    def document(self) -> VectorDocument:
        metadata: dict[str, Scalar] = {
            "level": int(self.level),
            "kind": self.kind.value,
            "ref": self.ref,
            "title": self.title,
            "domain": self.domain,
            "source": self.source,
            "certified": self.certified,
        }
        content = json.dumps({"text": self.text, **metadata}, sort_keys=True)
        digest = hashlib.sha256(content.encode()).hexdigest()[:12]
        return VectorDocument(id=f"{self.id}#{digest}", text=self.text, metadata=metadata)


class CardHit(CoreModel):
    id: str
    score: float
    level: CardLevel
    kind: CardKind
    ref: str
    title: str
    text: str
    domain: str
    source: str
    certified: bool

    @classmethod
    def of(cls, hit: SearchHit) -> CardHit:
        meta = hit.metadata
        return cls(
            id=hit.id.partition("#")[0],  # the card id, without the content hash
            score=hit.score,
            level=CardLevel(int(meta["level"])),
            kind=CardKind(str(meta["kind"])),
            ref=str(meta["ref"]),
            title=str(meta.get("title", "")),
            text=hit.text,
            domain=str(meta.get("domain", "")),
            source=str(meta.get("source", "")),
            certified=bool(meta.get("certified", False)),
        )


class RebuildResult(CoreModel):
    cards: NonNegativeInt
    embedded: NonNegativeInt = 0
    """New or changed cards (the rest were already indexed as they are)."""
    removed: NonNegativeInt
    by_kind: dict[str, NonNegativeInt]


def words(identifier: str) -> str:
    """``gross_order_value`` -> ``gross order value``; ``silver.sz_fc_master`` -> ``sz fc
    master`` (the namespace is dropped)."""
    return identifier.rsplit(".", 1)[-1].replace("_", " ").strip()


def _sentence(*parts: str) -> str:
    return " ".join(p.strip() for p in parts if p and p.strip())


def _also(label: str, names: Iterable[str]) -> str:
    unique = list(dict.fromkeys(n for n in names if n))
    return f"{label}: {', '.join(unique)}." if unique else ""


def _terms_by_target(model: SemanticModel) -> dict[str, list[str]]:
    terms: dict[str, list[str]] = defaultdict(list)
    for term, target in model.vocabulary.terms.items():
        terms[target].append(term)
    return terms


def _metric_how(metric: Metric) -> str:
    what = f"of {words(metric.column)}" if metric.column else "of rows"
    how = f"{metric.aggregation.value.replace('_', ' ')} {what}"
    if metric.filters:
        how += (
            " where "
            + ", ".join(
                f"{words(f.dimension)} {f.op.value.replace('_', ' ')} "
                + ", ".join(str(v) for v in f.values)
                for f in metric.filters
            ).strip()
        )
    return how


def _entity_card(entity: Entity, terms: Sequence[str]) -> Card:
    return Card(
        kind=CardKind.ENTITY,
        ref=entity.name,
        title=words(entity.name),
        text=_sentence(
            f"{words(entity.name)} ({entity.name}).",
            entity.description,
            _also("Also called", [*entity.synonyms, *terms]),
            f"Domain {entity.domain}. Table {entity.table}.",
            _also("Measures", [words(m.name) for m in entity.metrics]),
            _also("Sliced by", [words(d.name) for d in entity.dimensions]),
        ),
        domain=entity.domain,
        source=entity.source,
        certified=any(m.certified for m in entity.metrics),
    )


def _member_cards(entity: Entity, terms: Mapping[str, Sequence[str]]) -> list[Card]:
    cards: list[Card] = []
    # the entity's own names travel with each member: "dark stores" finds fc_count
    owner = words(entity.name)
    if entity.synonyms or terms.get(entity.name):
        owner += f" ({', '.join(dict.fromkeys([*entity.synonyms, *terms.get(entity.name, ())]))})"
    for metric in entity.metrics:
        ref = f"{entity.name}.{metric.name}"
        cards.append(
            Card(
                kind=CardKind.METRIC,
                ref=ref,
                title=f"{words(metric.name)} of {words(entity.name)}",
                text=_sentence(
                    f"{words(metric.name)} ({ref}): a metric of {owner}.",
                    metric.description,
                    _also("Also called", [*metric.synonyms, *terms.get(ref, ())]),
                    f"Computed as {_metric_how(metric)}.",
                    "Certified." if metric.certified else "",
                ),
                domain=entity.domain,
                source=entity.source,
                certified=metric.certified,
            )
        )
    for dimension in entity.dimensions:
        ref = f"{entity.name}.{dimension.name}"
        cards.append(
            Card(
                kind=CardKind.DIMENSION,
                ref=ref,
                title=f"{words(dimension.name)} of {words(entity.name)}",
                text=_sentence(
                    f"{words(dimension.name)} ({ref}): a {dimension.type.value} attribute"
                    f" of {owner} to group or filter by.",
                    dimension.description,
                    _also("Also called", [*dimension.synonyms, *terms.get(ref, ())]),
                ),
                domain=entity.domain,
                source=entity.source,
            )
        )
    return cards


def _domain_cards(model: SemanticModel) -> list[Card]:
    by_domain: dict[str, list[Entity]] = defaultdict(list)
    for entity in model.entities:
        by_domain[entity.domain].append(entity)
    return [
        Card(
            kind=CardKind.DOMAIN,
            ref=domain,
            title=words(domain),
            text=_sentence(
                f"{words(domain)} domain.",
                _also("Covers", [words(e.name) for e in entities]),
                _also("Also", [s for e in entities for s in e.synonyms]),
                _also("Key measures", [words(m.name) for e in entities for m in e.metrics][:12]),
            ),
            domain=domain,
            certified=any(m.certified for e in entities for m in e.metrics),
        )
        for domain, entities in sorted(by_domain.items())
    ]


def _table_card(source: str, table: ObjectSummary) -> Card:
    label = f"{table.namespace}.{table.name}"
    return Card(
        kind=CardKind.TABLE,
        ref=f"{source}.{label}",
        title=label,
        text=_sentence(
            f"{words(table.name)} ({label}): a {table.kind.value} in {source}"
            " not yet in the semantic model.",
            table.description or "",
        ),
        source=source,
    )


def build_cards(
    model: SemanticModel, tables: Mapping[str, Sequence[ObjectSummary]] | None = None
) -> list[Card]:
    """Every card for the model, plus a table card for each live catalog table (by source)
    that no entity is built on."""
    terms = _terms_by_target(model)
    cards = _domain_cards(model)
    for entity in model.entities:
        cards.append(_entity_card(entity, terms.get(entity.name, ())))
        cards.extend(_member_cards(entity, terms))
    modelled = {(e.source, e.table) for e in model.entities}
    for source, objects in sorted((tables or {}).items()):
        for table in objects:
            if table.removed or (source, f"{table.namespace}.{table.name}") in modelled:
                continue
            cards.append(_table_card(source, table))
    return cards


class CardIndex:
    """The cards in a vector store collection."""

    def __init__(self, vectors: VectorStore, collection: str = CARDS_COLLECTION) -> None:
        self._vectors = vectors
        self._collection = collection

    async def plan(self, cards: Sequence[Card]) -> CardPlan:
        """What ``apply`` will change: the documents not yet indexed as they are, and the
        indexed ids no card has any more."""
        if duplicates := sorted(i for i, n in Counter(c.id for c in cards).items() if n > 1):
            raise ValueError(f"cards with the same id: {', '.join(duplicates)}")
        documents = {d.id: d for d in (c.document() for c in cards)}
        indexed = await self._vectors.ids(self._collection)
        return CardPlan(
            cards=tuple(cards),
            fresh=tuple(d for i, d in documents.items() if i not in indexed),
            stale=tuple(sorted(indexed - documents.keys())),
        )

    async def apply(self, plan: CardPlan, progress: Progress | None = None) -> RebuildResult:
        """Embed the plan's new or changed cards (counted on ``progress``, which should already
        expect ``len(plan.fresh)``) and delete the stale ones."""
        await upsert_in_batches(
            lambda batch: self._vectors.upsert(self._collection, batch), plan.fresh, progress
        )
        await self._vectors.delete(self._collection, list(plan.stale))
        by_kind = dict.fromkeys((k.value for k in CardKind), 0)
        for card in plan.cards:
            by_kind[card.kind.value] += 1
        return RebuildResult(
            cards=len(plan.cards),
            embedded=len(plan.fresh),
            removed=len(plan.stale),
            by_kind=by_kind,
        )

    async def rebuild(self, cards: Sequence[Card]) -> RebuildResult:
        return await self.apply(await self.plan(cards))

    async def search(
        self,
        query: str,
        *,
        top_k: PositiveInt = 10,
        level: CardLevel | None = None,
        kind: CardKind | None = None,
        domain: str | None = None,
        source: str | None = None,
    ) -> list[CardHit]:
        filters: dict[str, str | int] = {}
        if level is not None:
            filters["level"] = int(level)
        if kind is not None:
            filters["kind"] = kind.value
        if domain is not None:
            filters["domain"] = domain
        if source is not None:
            filters["source"] = source
        hits = await self._vectors.search(self._collection, query, top_k, filters or None)
        return [CardHit.of(h) for h in hits]


@dataclass(frozen=True)
class CardPlan:
    """What a card rebuild will do (``CardIndex.plan``), worked out before any embedding."""

    cards: tuple[Card, ...]
    fresh: tuple[VectorDocument, ...]
    stale: tuple[str, ...]


class IndexRebuild(CoreModel):
    cards: RebuildResult
    values: ValueRebuild | None


def dimension_columns(model: SemanticModel) -> dict[str, str]:
    """Each column a dimension reads (``column_key``) -> ``entity.dimension``; the first
    dimension wins when two read the same column."""
    found: dict[str, str] = {}
    for entity in model.entities:
        for dimension in entity.dimensions:
            key = column_key(entity.source, entity.table, dimension.column)
            found.setdefault(key, f"{entity.name}.{dimension.name}")
    return found


class CardService:
    """The semantic retrieval indexes: cards built from the semantic model and the live
    catalog, and (when given) the value index, whose values are tied to the dimensions that
    read their columns. Both are refreshed together after semantic changes."""

    def __init__(
        self,
        semantic: SemanticStore,
        catalog: CatalogStore,
        index: CardIndex,
        values: ValueIndex | None = None,
    ) -> None:
        self._semantic = semantic
        self._catalog = catalog
        self._browser = CatalogBrowser(catalog)
        self.index = index
        self.values = values

    async def cards(self) -> list[Card]:
        tables = {
            s.source_id: await self._browser.objects(s.source_id)
            for s in await self._catalog.list_sources()
        }
        return build_cards(await self._semantic.load(), tables)

    async def refresh(self, progress: Progress | None = None) -> RebuildResult:
        """Bring the cards up to date: only new or changed ones are embedded. ``progress``
        learns how many, then counts them."""
        if progress is not None:
            progress.at("Reading the semantic model and catalog")
        plan = await self.index.plan(await self.cards())
        if progress is not None:
            progress.expect(len(plan.fresh))
            progress.at(f"Embedding {len(plan.fresh)} new or changed cards")
        return await self.index.apply(plan, progress)

    async def refresh_values(self) -> ValueRebuild | None:
        if self.values is None:
            return None
        return await self.values.rebuild(dimension_columns(await self._semantic.load()))

    async def refresh_all(self, progress: Progress | None = None) -> IndexRebuild:
        """Cards and the value index. Everything to embed is worked out first, so
        ``progress`` knows the whole amount before the first batch."""
        if progress is not None:
            progress.at("Reading the semantic model and catalog")
        cards = await self.index.plan(await self.cards())
        values = (
            await self.values.plan(dimension_columns(await self._semantic.load()))
            if self.values is not None
            else None
        )
        if progress is not None:
            progress.expect(len(cards.fresh) + (len(values.fresh) if values else 0))
            progress.at(f"Embedding {len(cards.fresh)} new or changed cards")
        rebuilt = await self.index.apply(cards, progress)
        if self.values is None or values is None:
            return IndexRebuild(cards=rebuilt, values=None)
        if progress is not None:
            progress.at(f"Embedding {len(values.fresh)} new values")
        return IndexRebuild(cards=rebuilt, values=await self.values.apply(values, progress))
