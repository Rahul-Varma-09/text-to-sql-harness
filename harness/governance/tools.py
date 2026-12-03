"""The agent-facing tools that exist today (P6.1), as specs and contracts. Handlers are bound
in the application layer (``app/capabilities.py``), which holds the services they call.

All five read; none changes anything. Tools with side effects arrive with the features that
need them (digests and delivery in P7, analysis steps in P9) and register the same way.

Contracts are self-contained (plain literals, ``QueryIR`` from the core) so a tool's shape
doesn't move when another module's internals do: changing one means a new version.
"""

from typing import Final, Literal

from pydantic import Field

from harness.core import QueryIR, Role
from harness.governance.registry import Effect, ToolContract, ToolSpec

EVERYONE: Final = frozenset(Role)
CATALOG_READERS: Final = frozenset(
    {Role.ANALYST, Role.DATA_ENGINEER, Role.DATA_STEWARD, Role.DOMAIN_HEAD, Role.ADMIN}
)
"""The same roles that read the catalog and semantic layer through the API."""

Scalar = str | int | float | bool | None


# ------------------------------------------------------------------ query.ask


class AskInput(ToolContract):
    question: str = Field(min_length=1)
    session_id: str | None = None
    """Continue this conversation (a follow-up builds on its last answer); none starts one."""


class AskSection(ToolContract):
    title: str
    body: str
    """Markdown."""


class AskColumn(ToolContract):
    name: str
    """The member reference (``orders.revenue``)."""
    label: str
    role: Literal["dimension", "time", "metric"]
    format: Literal["number", "currency", "percent"]


class AskOutput(ToolContract):
    outcome: Literal[
        "answered",
        "clarify",
        "out_of_scope",
        "refused",
        "not_available",
        "cannot_answer",
        "failed",
    ]
    session_id: str | None
    turn: int | None
    message: str = ""
    """For an outcome without an answer: what to tell the user (the clarifying question)."""
    headline: str = ""
    sections: tuple[AskSection, ...] = ()
    columns: tuple[AskColumn, ...] = ()
    rows: tuple[tuple[Scalar, ...], ...] = ()
    truncated: bool = False
    """More rows existed than were returned."""
    query: QueryIR | None = None
    """The semantic query that was answered."""
    sql: str | None = None
    """The statement the source ran (row policies apply in the database)."""


ASK: Final = ToolSpec(
    name="query.ask",
    version="1.0.0",
    summary="Answer a business question from certified metrics, with the rows and the SQL.",
    description=(
        "Ask a question in plain words, as a user would in chat. The harness routes it, "
        "builds a semantic query, runs it under the caller's database role and writes a "
        "checked answer. Pass session_id to ask a follow-up to an earlier answer. Questions "
        "that need raw records or multi-step investigation come back as not_available."
    ),
    effect=Effect.READ,
    roles=EVERYONE,
    input_model=AskInput,
    output_model=AskOutput,
    budget_units=5,  # a model call or three and a warehouse query
    examples=(
        {"question": "Revenue by customer city last month"},
        {"question": "now by order status", "session_id": "3f2b6a0e-session"},
    ),
)


# ------------------------------------------------------------------ query.conversation


class ConversationInput(ToolContract):
    session_id: str = Field(min_length=1)


class ConversationTurn(ToolContract):
    number: int
    question: str
    status: Literal["open", "answered", "failed"]
    route: str | None
    headline: str
    rows: int | None
    query: QueryIR | None


class ConversationOutput(ToolContract):
    session_id: str
    turns: tuple[ConversationTurn, ...]


CONVERSATION: Final = ToolSpec(
    name="query.conversation",
    version="1.0.0",
    summary="Read one of the caller's conversations: each question, its headline and query.",
    description=(
        "The turns of a conversation the caller owns (or acts for), oldest first: the "
        "question, how it was routed, the semantic query and the answer's headline. Another "
        "user's conversation is refused."
    ),
    effect=Effect.READ,
    roles=EVERYONE,
    input_model=ConversationInput,
    output_model=ConversationOutput,
    examples=({"session_id": "3f2b6a0e-session"},),
)


# ------------------------------------------------------------------ semantic.search

CardKind = Literal["domain", "entity", "table", "dimension", "metric"]


class SearchInput(ToolContract):
    text: str = Field(min_length=1, max_length=500)
    kind: CardKind | None = None
    domain: str | None = None
    top_k: int = Field(default=10, ge=1, le=50)


class SearchHit(ToolContract):
    ref: str
    """``orders.revenue``, ``orders``, or a domain name."""
    kind: CardKind
    title: str
    text: str
    domain: str
    certified: bool
    score: float


class SearchOutput(ToolContract):
    hits: tuple[SearchHit, ...]


SEARCH: Final = ToolSpec(
    name="semantic.search",
    version="1.0.0",
    summary="Find metrics, dimensions and entities in the semantic layer by meaning.",
    description=(
        "Search the semantic layer's cards (domains, entities, metrics, dimensions and the "
        "tables not yet modelled) for text, best first. Use it to learn which members can "
        "answer a question before asking it."
    ),
    effect=Effect.READ,
    roles=CATALOG_READERS,
    input_model=SearchInput,
    output_model=SearchOutput,
    examples=({"text": "revenue by city"}, {"text": "fleet size", "kind": "metric", "top_k": 5}),
)


# ------------------------------------------------------------------ semantic.describe


class DescribeMemberInput(ToolContract):
    ref: str = Field(pattern=r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")
    """``entity.member``, e.g. ``orders.revenue``."""


class MemberOutput(ToolContract):
    ref: str
    kind: Literal["metric", "dimension"]
    entity: str
    domain: str
    description: str
    synonyms: tuple[str, ...]
    certified: bool
    """Metrics only; dimensions are always false."""
    aggregation: str | None
    """Metrics: ``sum``, ``count``, ``avg``...; dimensions: none."""
    format: Literal["number", "currency", "percent"] | None
    type: str | None
    """Dimensions: ``string``, ``time``, ``boolean``...; metrics: none."""


DESCRIBE_MEMBER: Final = ToolSpec(
    name="semantic.describe",
    version="1.0.0",
    summary="How a metric or dimension is defined, and whether the metric is certified.",
    description=(
        "The definition of one semantic-layer member: its entity and domain, description, "
        "synonyms, and for a metric its aggregation, format and certification."
    ),
    effect=Effect.READ,
    roles=CATALOG_READERS,
    input_model=DescribeMemberInput,
    output_model=MemberOutput,
    examples=({"ref": "orders.revenue"},),
)


# ------------------------------------------------------------------ catalog.describe_object


class DescribeObjectInput(ToolContract):
    source_id: str = Field(min_length=1)
    object: str = Field(pattern=r"^[^.\s]+\.[^.\s]+$")
    """``namespace.name``, e.g. ``silver.order_summary``."""


class ObjectColumn(ToolContract):
    name: str
    native_type: str
    group: str | None
    """The column's group (``money``, ``status_type``...), once assigned."""
    description: str
    null_share: float | None
    distinct: int | None
    top_values: tuple[str, ...]
    """The most frequent values: data, so masked for callers not cleared to see it."""


class ObjectOutput(ToolContract):
    source_id: str
    object: str
    kind: str
    description: str
    estimated_rows: int | None
    primary_key: tuple[str, ...]
    columns: tuple[ObjectColumn, ...]


DESCRIBE_OBJECT: Final = ToolSpec(
    name="catalog.describe_object",
    version="1.0.0",
    summary="A warehouse table's columns: types, groups, descriptions and profiles.",
    description=(
        "One catalog object of a registered source, as ingestion found it: each column's "
        "type, group, description and profile (share of nulls, distinct values, the most "
        "frequent values)."
    ),
    effect=Effect.READ,
    roles=CATALOG_READERS,
    input_model=DescribeObjectInput,
    output_model=ObjectOutput,
    sensitive_fields=("columns[].top_values",),
    examples=({"source_id": "dw_ch", "object": "silver.order_summary"},),
)


BUILTIN_SPECS: Final = (ASK, CONVERSATION, SEARCH, DESCRIBE_MEMBER, DESCRIBE_OBJECT)
