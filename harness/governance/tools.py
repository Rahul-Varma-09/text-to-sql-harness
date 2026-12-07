"""The agent-facing tools that exist today (P6.1), as specs and contracts. Handlers are bound
in the application layer (``app/capabilities.py``), which holds the services they call.

The read tools change nothing (``insights.explain_change`` arrived with P7.4). The delivery
tools (P7.9) reach outside the harness, so each call waits for a person's approval:
``insights.send_digest`` and ``insights.create_ticket``. Analysis steps (P9) register the
same way.

Contracts are self-contained (plain literals, ``QueryIR`` from the core) so a tool's shape
doesn't move when another module's internals do: changing one means a new version.
"""

from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import Field, JsonValue, StringConstraints

from harness.core import EMAIL, Filter, Period, QueryIR, Role
from harness.governance.registry import Effect, ToolContract, ToolSpec

EVERYONE: Final = frozenset(Role)
CATALOG_READERS: Final = frozenset(
    {Role.ANALYST, Role.DATA_ENGINEER, Role.DATA_STEWARD, Role.DOMAIN_HEAD, Role.ADMIN}
)
"""The same roles that read the catalog and semantic layer through the API."""
CATALOG_STEWARDS: Final = frozenset({Role.DATA_STEWARD, Role.DOMAIN_HEAD, Role.ADMIN})
"""The roles that decide catalog artifacts in the review queue (P2.3), and read its leftovers."""
INSIGHT_SENDERS: Final = frozenset({Role.ANALYST, Role.DOMAIN_HEAD, Role.ADMIN})
"""Who may ask for a digest or a ticket to go out (a person still approves each)."""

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


# ------------------------------------------------------------------ catalog.leftovers (P9.7)

LeftoverKind = Literal["column_group", "description", "relationship", "numeric_text"]
LeftoverStatus = Literal["provisional", "review", "hidden"]


class LeftoversInput(ToolContract):
    source_id: str = Field(min_length=1)
    kind: LeftoverKind | None = None
    """Only this kind of artifact; none: every kind."""
    statuses: tuple[LeftoverStatus, ...] = ("provisional", "review", "hidden")
    limit: int = Field(default=20, ge=1, le=50)
    offset: int = Field(default=0, ge=0)


class LeftoverEvidence(ToolContract):
    kind: str
    score: float
    detail: str


class Leftover(ToolContract):
    artifact_id: str
    version: int
    """The version seen: a proposal names it, so a reviewer knows it is still what was read."""
    kind: str
    subject: str
    status: str
    confidence: float | None
    impact: float | None
    priority: float
    """``impact x (1 - confidence)``: the order of the list, highest first."""
    payload: dict[str, JsonValue]
    """What ingestion concluded (``group``, ``text``, ``join``, ``cardinality``...), without
    any data values."""
    examples: tuple[str, ...]
    """Data values the conclusion rests on (numbers stored as text): masked unless cleared."""
    reason: str
    """Why it is where it is (its tier, or a reviewer's note)."""
    evidence: tuple[LeftoverEvidence, ...]
    updated_by: str


class LeftoversOutput(ToolContract):
    source_id: str
    total: int
    items: tuple[Leftover, ...]


LEFTOVERS: Final = ToolSpec(
    name="catalog.leftovers",
    version="1.0.0",
    summary="What ingestion couldn't settle in a source, most consequential doubt first.",
    description=(
        "The source's column groups, descriptions, relationships and numbers-as-text findings "
        "that are provisional (used with a caveat), waiting for review, or hidden, ranked by "
        "impact x uncertainty: each with what ingestion concluded, its confidence, the "
        "evidence and the version. Reading changes nothing."
    ),
    effect=Effect.READ,
    roles=CATALOG_STEWARDS,
    input_model=LeftoversInput,
    output_model=LeftoversOutput,
    sensitive_fields=("items[].examples",),
    examples=(
        {"source_id": "dw_ch"},
        {"source_id": "dw_ch", "kind": "relationship", "statuses": ["provisional"], "limit": 10},
    ),
)


# ------------------------------------------------------------------ insights.explain_change


class ExplainChangeInput(ToolContract):
    metric: str = Field(pattern=r"^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$")
    per: str | None = None
    """Explain ``metric / per`` (two sums or counts: cancellations per order)."""
    weight: str | None = None
    """For an average: the count it averages over (default: its entity's count)."""
    time: str
    """The time dimension the periods are on."""
    current: Period
    baseline: Period | None = None
    """Default: the period just before ``current`` (or a year earlier, per ``versus``)."""
    versus: Literal["previous", "year_ago"] = "previous"
    dimensions: tuple[str, ...] = Field(min_length=1, max_length=8)
    filters: tuple[Filter, ...] = ()
    top: int = Field(default=5, ge=1, le=50)


class ChangeSegment(ToolContract):
    segment: Scalar
    label: str
    baseline: float | None
    current: float | None
    change: float
    """This segment's part of the total change; the segments add up to it."""
    share: float | None
    baseline_share: float
    current_share: float
    mix: float | None
    """Ratios: the part from this segment's share of the weight moving."""
    rate: float | None
    """Ratios: the part from this segment's own rate moving."""


class ChangeBreakdown(ToolContract):
    dimension: str
    score: float
    """0 when the change is spread evenly over the segments, toward 1 when it sits in few."""
    segments: tuple[ChangeSegment, ...]
    other: float
    others: int
    residual: float
    mix: float | None
    rate: float | None
    truncated: bool


class ExplainChangeOutput(ToolContract):
    metric: str
    per: str | None
    weight: str | None
    kind: Literal["additive", "ratio"]
    baseline_start: str
    baseline_end: str
    current_start: str
    current_end: str
    baseline: float | None
    current: float | None
    change: float | None
    change_pct: float | None
    breakdowns: tuple[ChangeBreakdown, ...]
    """Most explanatory dimension first."""
    summary: str
    evidence: tuple[QueryIR, ...]
    notes: tuple[str, ...]


EXPLAIN_CHANGE: Final = ToolSpec(
    name="insights.explain_change",
    version="1.0.0",
    summary="Why a metric moved between two periods: each segment's part of the change.",
    description=(
        "Compare a metric over two periods and split the change by each dimension given, so "
        "the segments' parts add up to the whole change. Sums and counts split directly; a "
        "ratio (per) or an average splits into mix (segments' weight shifting) and rate "
        "(segments' own rates moving). Dimensions come back most explanatory first, with the "
        "queries behind every number. Drill down by adding the top segment as a filter."
    ),
    effect=Effect.READ,
    roles=EVERYONE,
    input_model=ExplainChangeInput,
    output_model=ExplainChangeOutput,
    budget_units=3,  # two to eighteen warehouse queries, no model
    examples=(
        {
            "metric": "orders.revenue",
            "time": "orders.order_date",
            "current": {"kind": "relative", "unit": "week", "count": 1},
            "dimensions": ["orders.payment_method", "orders.order_status"],
        },
        {
            "metric": "orders.cancelled_orders",
            "per": "orders.order_count",
            "time": "orders.order_date",
            "current": {"kind": "relative", "unit": "month", "count": 1},
            "versus": "year_ago",
            "dimensions": ["orders.payment_method"],
        },
    ),
)


# ------------------------------------------------------------------ insights delivery (P7.9)


class PreviewDigestInput(ToolContract):
    domain: str | None = None
    """One domain's findings; none: every domain."""
    limit: int | None = Field(default=None, ge=1, le=50)
    """At most this many (capped by INSIGHTS_DIGEST_MAX_ITEMS)."""
    min_impact: float | None = Field(default=None, ge=0)


class DigestEntry(ToolContract):
    finding_id: UUID
    kind: str
    category: str
    domain: str
    headline: str
    what_happened: str
    why_it_matters: str
    next_step: str
    impact: float | None
    confidence: float
    verdict: Literal["approve", "hold", "reject"] | None
    validation: str | None
    template: bool
    """Written by the template, not the model (the model failed or invented a number)."""


class DigestOutput(ToolContract):
    title: str
    domain: str | None
    finding_ids: tuple[UUID, ...]
    items: tuple[DigestEntry, ...]
    money_at_stake: float
    currency: str
    markdown: str


PREVIEW_DIGEST: Final = ToolSpec(
    name="insights.preview_digest",
    version="1.0.0",
    summary="The digest that would go out now: open findings, narrated, most at stake first.",
    description=(
        "Build (but don't send) a digest of open findings for one domain or all: each "
        "narrated with what happened, why it matters and a next step, Laya's verdict and the "
        "evidence check. Findings Laya rejected are left out. Pass the finding_ids to "
        "insights.send_digest to send exactly these."
    ),
    effect=Effect.READ,
    roles=INSIGHT_SENDERS,
    input_model=PreviewDigestInput,
    output_model=DigestOutput,
    budget_units=3,  # a narration per finding
    examples=({"domain": "sales", "limit": 5},),
)


class SendDigestInput(ToolContract):
    finding_ids: tuple[UUID, ...] = Field(min_length=1, max_length=50)
    """Exactly what goes out (from insights.preview_digest), in this order."""
    recipients: tuple[Annotated[str, StringConstraints(pattern=EMAIL)], ...] = Field(
        min_length=1, max_length=20
    )
    domain: str | None = None
    """Names the digest after a domain."""
    note: str = Field(default="", max_length=1000)
    """A line for the approver and the recipients (it opens the message)."""


class SendDigestOutput(ToolContract):
    delivery_id: str
    channel: str
    delivered_at: str
    recipients: tuple[str, ...]
    subject: str
    finding_ids: tuple[UUID, ...]


SEND_DIGEST: Final = ToolSpec(
    name="insights.send_digest",
    version="1.0.0",
    summary="Send a digest of chosen findings to people: held until a person approves.",
    description=(
        "Email a digest of exactly these findings (narrated as in insights.preview_digest) "
        "to the recipients. The call is held: it runs only once a person approves it, with "
        "Laya's verdict on the findings beside it. Closed findings and ones Laya rejected "
        "are refused."
    ),
    effect=Effect.EXTERNAL,
    roles=INSIGHT_SENDERS,
    input_model=SendDigestInput,
    output_model=SendDigestOutput,
    needs_approval=True,
    budget_units=5,
    examples=(
        {
            "finding_ids": ["0b6c8f6e-3f1d-4c7a-9d55-2f1e8a7c4b10"],
            "recipients": ["sales-head@example.com"],
            "domain": "sales",
        },
    ),
)


class CreateTicketInput(ToolContract):
    finding_id: UUID
    priority: Literal["low", "normal", "high"] = "normal"
    assignee: str | None = Field(default=None, max_length=200)
    note: str = Field(default="", max_length=1000)


class CreateTicketOutput(ToolContract):
    ticket_id: str
    url: str | None
    channel: str
    created_at: str
    finding_id: UUID
    title: str


CREATE_TICKET: Final = ToolSpec(
    name="insights.create_ticket",
    version="1.0.0",
    summary="Open a ticket for one finding in the team's tracker: held until a person approves.",
    description=(
        "Write the finding up (narrated: what happened, why it matters, the next step, the "
        "evidence check and Laya's verdict) as a ticket. The call is held until a person "
        "approves it. Closed findings and ones Laya rejected are refused."
    ),
    effect=Effect.EXTERNAL,
    roles=INSIGHT_SENDERS,
    input_model=CreateTicketInput,
    output_model=CreateTicketOutput,
    needs_approval=True,
    budget_units=3,
    examples=({"finding_id": "0b6c8f6e-3f1d-4c7a-9d55-2f1e8a7c4b10", "priority": "high"},),
)


# ------------------------------------------------------------------ skills (P9.2)

SkillName = Annotated[str, StringConstraints(pattern=r"^[a-z0-9]+(?:-[a-z0-9]+)*$")]


class ListSkillsInput(ToolContract):
    names: tuple[SkillName, ...] | None = None
    """Only these skills; none: every active skill."""


class SkillCardOutput(ToolContract):
    name: str
    version: str
    description: str


class ListSkillsOutput(ToolContract):
    skills: tuple[SkillCardOutput, ...]


LIST_SKILLS: Final = ToolSpec(
    name="skills.list_skills",
    version="1.0.0",
    summary="The skills available to you: each one's name and what it is for.",
    description=(
        "List the active skills, each with a one-line description of when to use it. Read the "
        "list first, then load only the skill the task needs with skills.load_skill: its full "
        "instructions are long."
    ),
    effect=Effect.READ,
    roles=EVERYONE,
    input_model=ListSkillsInput,
    output_model=ListSkillsOutput,
    examples=({}, {"names": ["root-cause-analysis", "growth-playbooks"]}),
)


class LoadSkillInput(ToolContract):
    name: SkillName


class LoadSkillOutput(ToolContract):
    name: str
    version: str
    description: str
    instructions: str
    """The skill's full instructions, in Markdown."""
    content_hash: str


LOAD_SKILL: Final = ToolSpec(
    name="skills.load_skill",
    version="1.0.0",
    summary="One skill's full instructions, for the task you are about to do.",
    description=(
        "Load the active version of a skill named by skills.list_skills: its instructions in "
        "full, with the version and content hash that identify exactly what you were given."
    ),
    effect=Effect.READ,
    roles=EVERYONE,
    input_model=LoadSkillInput,
    output_model=LoadSkillOutput,
    examples=({"name": "root-cause-analysis"},),
)

BUILTIN_SPECS: Final = (
    ASK,
    CONVERSATION,
    SEARCH,
    DESCRIBE_MEMBER,
    DESCRIBE_OBJECT,
    LEFTOVERS,
    EXPLAIN_CHANGE,
    PREVIEW_DIGEST,
    SEND_DIGEST,
    CREATE_TICKET,
    LIST_SKILLS,
    LOAD_SKILL,
)
