"""The value index (P2.9): which column holds "Pune", "cancelled" or "COD".

Low-cardinality string columns (at most ``INGEST_VALUE_MAX_DISTINCT`` distinct values) are
indexed value by value from what profiling already found (``ColumnProfile.top_values``), so
building the index never queries the source. Values come from the profiling sample: a value too
rare to be sampled is not indexed.

One document per (source, object, column, value). Its text is the value alone, so a search
matches the value, not the column's name; its metadata says where the value lives, which
semantic dimension reads that column (when one does) and how common the value is.

**Resolving.** ``resolve(text)`` searches the index with a term or a whole question and ranks
the columns that hold a matching value:

1. values that appear in the text as whole words, before near matches;
2. columns of the entities the question is about (``entities``, e.g. from card search);
3. columns a semantic dimension reads, before unmodelled ones;
4. the value's share of the sampled rows, then the search score.

So "Pune" with no context prefers a modelled ``city`` dimension; about vehicles, it resolves to
``vehicles.city``; about shipments, to ``shipments.customer_city``.

**Rebuilding** compares by document id, which includes a hash of the document's content: only
new or changed documents are embedded again, and the rest are deleted.
"""

import hashlib
import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass

from pydantic import NonNegativeFloat, NonNegativeInt, PositiveInt

from harness.core import (
    CatalogStore,
    ColumnProfile,
    CoreModel,
    Scalar,
    SearchHit,
    VectorDocument,
    VectorStore,
)
from harness.knowledge.progress import Progress, upsert_in_batches

VALUES_COLLECTION = "values"
MAX_VALUE_LENGTH = 100
"""Longer strings are free text, not values anyone names in a question."""
SEARCH_DEPTH = 200
"""How many documents a resolve reads: a common value ("Pune") lives in dozens of columns."""


class ColumnValue(CoreModel):
    source: str
    object: str
    """``namespace.name``."""
    column: str
    value: str
    count: NonNegativeInt
    share: NonNegativeFloat
    """``count`` over the profile's sampled rows."""
    dimension: str = ""
    """``entity.dimension`` reading this column, or empty when none does."""

    @property
    def key(self) -> str:
        return f"{self.source}.{self.object}.{self.column}={self.value}"

    @property
    def entity(self) -> str:
        return self.dimension.partition(".")[0]

    def metadata(self) -> dict[str, Scalar]:
        return {
            "value": self.value,
            "source": self.source,
            "object": self.object,
            "column": self.column,
            "count": self.count,
            "share": self.share,
            "dimension": self.dimension,
            "entity": self.entity,
            "modelled": bool(self.dimension),
        }

    def document(self) -> VectorDocument:
        metadata = self.metadata()
        digest = hashlib.sha256(json.dumps(metadata, sort_keys=True).encode()).hexdigest()[:12]
        return VectorDocument(id=f"{self.key}#{digest}", text=self.value, metadata=metadata)


class KnownValues(CoreModel):
    values: tuple[str, ...] = ()
    """Most common first."""
    complete: bool = False
    """``values`` is every value the column holds, not just its most frequent."""


class ValueMatch(CoreModel):
    value: str
    source: str
    object: str
    column: str
    dimension: str
    entity: str
    count: NonNegativeInt
    share: NonNegativeFloat
    exact: bool
    """The value appears in the text as whole words (case ignored)."""
    score: float


@dataclass(frozen=True)
class ValuePlan:
    """What a value index rebuild will do (``ValueIndex.plan``), worked out before any
    embedding so a progress bar knows the whole amount up front."""

    entries: tuple[ColumnValue, ...]
    fresh: tuple[VectorDocument, ...]
    """Documents not yet indexed: the ones to embed."""
    stale: tuple[str, ...]
    """Indexed ids no longer among the values."""
    values: int


class ValueRebuild(CoreModel):
    columns: NonNegativeInt
    values: NonNegativeInt
    embedded: NonNegativeInt
    """New or changed documents (the rest were already indexed)."""
    removed: NonNegativeInt


def column_key(source: str, obj: str, column: str) -> str:
    """A column's key in ``dimensions`` (column -> the dimension reading it), e.g.
    ``dw_ch.silver.sz_vehicle.city``."""
    return f"{source}.{obj}.{column}"


def indexable(profile: ColumnProfile, max_distinct: int) -> list[tuple[str, int]]:
    """The values of a low-cardinality string column worth indexing (empty when it isn't one)."""
    if profile.distinct_estimate == 0 or profile.distinct_estimate > max_distinct:
        return []
    values = [(v, n) for v, n in profile.top_values if isinstance(v, str)]
    if len(values) != len(profile.top_values):
        return []  # numbers, flags and dates are not values people name
    return [(v.strip(), n) for v, n in values if v.strip() and len(v.strip()) <= MAX_VALUE_LENGTH]


def mentions(text: str, value: str) -> bool:
    """``value`` appears in ``text`` as whole words, case ignored."""
    pattern = r"(?<!\w)" + r"\s+".join(map(re.escape, value.split())) + r"(?!\w)"
    return re.search(pattern, text, re.IGNORECASE) is not None


class ValueIndex:
    def __init__(
        self,
        catalog: CatalogStore,
        vectors: VectorStore,
        *,
        max_distinct: PositiveInt,
        collection: str = VALUES_COLLECTION,
    ) -> None:
        self._catalog = catalog
        self._vectors = vectors
        self._max_distinct = max_distinct
        self._collection = collection
        self._known: dict[str, tuple[str, ...]] = {}
        self._complete: dict[str, bool] = {}

    async def entries(self, dimensions: Mapping[str, str] | None = None) -> list[ColumnValue]:
        """Every indexable value of every live object in every registered source."""
        dimensions = dimensions or {}
        found: list[ColumnValue] = []
        complete: dict[str, bool] = {}
        for source in await self._catalog.list_sources():
            for obj in await self._catalog.list_objects(source.source_id):
                label = f"{obj.object.ref.namespace}.{obj.object.ref.name}"
                for stored in await self._catalog.get_profiles(obj.object_id):
                    profile = stored.profile
                    sampled = max(profile.sampled_rows, 1)
                    values = indexable(profile, self._max_distinct)
                    dimension = dimensions.get(
                        column_key(source.source_id, label, profile.column), ""
                    )
                    if dimension and values:
                        # the profile keeps only its most frequent values
                        complete[dimension] = len(values) >= profile.distinct_estimate
                    for value, count in values:
                        found.append(
                            ColumnValue(
                                source=source.source_id,
                                object=label,
                                column=profile.column,
                                value=value,
                                count=count,
                                share=min(count / sampled, 1.0),
                                dimension=dimension,
                            )
                        )
        self._complete = complete
        return found

    def known_values(self, dimension: str) -> KnownValues:
        """The values of a low-cardinality dimension, most common first, as of the last
        ``rebuild`` in this process; none for other dimensions or before any rebuild."""
        return KnownValues(
            values=self._known.get(dimension, ()),
            complete=self._complete.get(dimension, False),
        )

    async def plan(self, dimensions: Mapping[str, str] | None = None) -> ValuePlan:
        """What ``apply`` will change: read the profiles, compare with what is indexed."""
        entries = await self.entries(dimensions)
        documents = {d.id: d for d in (e.document() for e in entries)}
        indexed = await self._vectors.ids(self._collection)
        return ValuePlan(
            entries=tuple(entries),
            fresh=tuple(d for i, d in documents.items() if i not in indexed),
            stale=tuple(sorted(indexed - documents.keys())),
            values=len(documents),
        )

    async def apply(self, plan: ValuePlan, progress: Progress | None = None) -> ValueRebuild:
        """Embed the plan's new values (counted on ``progress``, which should already expect
        ``len(plan.fresh)``) and drop the stale ones."""
        by_dimension: dict[str, list[ColumnValue]] = {}
        for entry in plan.entries:
            if entry.dimension:
                by_dimension.setdefault(entry.dimension, []).append(entry)
        self._known = {
            dimension: tuple(
                dict.fromkeys(e.value for e in sorted(found, key=lambda e: (-e.count, e.value)))
            )
            for dimension, found in by_dimension.items()
        }
        await upsert_in_batches(
            lambda batch: self._vectors.upsert(self._collection, batch), plan.fresh, progress
        )
        await self._vectors.delete(self._collection, list(plan.stale))
        return ValueRebuild(
            columns=len({(e.source, e.object, e.column) for e in plan.entries}),
            values=plan.values,
            embedded=len(plan.fresh),
            removed=len(plan.stale),
        )

    async def rebuild(self, dimensions: Mapping[str, str] | None = None) -> ValueRebuild:
        return await self.apply(await self.plan(dimensions))

    async def resolve(
        self,
        text: str,
        *,
        top_k: PositiveInt = 10,
        source: str | None = None,
        entities: Collection[str] = (),
        modelled_only: bool = False,
    ) -> list[ValueMatch]:
        filters: dict[str, Scalar] = {}
        if source is not None:
            filters["source"] = source
        if modelled_only:
            filters["modelled"] = True
        hits = list(
            await self._vectors.search(self._collection, text, SEARCH_DEPTH, filters or None)
        )
        if not modelled_only:  # modelled columns must not be crowded out of the search depth
            seen = {h.id for h in hits}
            modelled = {**filters, "modelled": True}
            more = await self._vectors.search(self._collection, text, SEARCH_DEPTH, modelled)
            hits += [h for h in more if h.id not in seen]
        matches = [_match(h, text) for h in hits]
        wanted = set(entities)
        matches.sort(
            key=lambda m: (
                not m.exact,
                m.entity not in wanted,
                not m.dimension,
                -m.share,
                -m.score,
                m.source,
                m.object,
                m.column,
            )
        )
        return matches[:top_k]


def _match(hit: SearchHit, text: str) -> ValueMatch:
    meta = hit.metadata
    value = str(meta["value"])
    return ValueMatch(
        value=value,
        source=str(meta["source"]),
        object=str(meta["object"]),
        column=str(meta["column"]),
        dimension=str(meta.get("dimension", "")),
        entity=str(meta.get("entity", "")),
        count=int(meta.get("count", 0)),
        share=float(meta.get("share", 0.0)),
        exact=mentions(text, value),
        score=hit.score,
    )


def ranked_columns(matches: Sequence[ValueMatch]) -> list[str]:
    """``source.object.column`` of each match, best first, once each."""
    return list(dict.fromkeys(column_key(m.source, m.object, m.column) for m in matches))
