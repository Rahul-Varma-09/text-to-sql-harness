"""Typed settings models. Every field maps to exactly one key in .env.example.

Field names map to environment keys through each section's prefix (``ApiSettings.host`` is
``API_HOST``). No field has a default: safe defaults live only in ``.env.example``, so a
missing key fails at startup instead of silently taking a value from code.
"""

import re
from collections.abc import Callable
from decimal import Decimal
from typing import Annotated, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    SecretStr,
    field_validator,
    model_validator,
)

from harness.core import Role

# ------------------------------------------------------------------ value types


def _blank_to_none(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


def _split_csv(value: object) -> object:
    if isinstance(value, str):
        return tuple(part.strip() for part in value.split(",") if part.strip())
    return value


def _required(value: object) -> object:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValueError("is empty; it must be set (see .env.example)")
    return value


def _min_secret_length(minimum: int) -> Callable[[SecretStr], SecretStr]:
    def check(value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < minimum:
            raise ValueError(f"must be at least {minimum} characters")
        return value

    return check


OptionalStr = Annotated[str | None, BeforeValidator(_blank_to_none)]
OptionalSecret = Annotated[SecretStr | None, BeforeValidator(_blank_to_none)]
OptionalPort = Annotated[
    Annotated[int, Field(ge=1, le=65535)] | None, BeforeValidator(_blank_to_none)
]
Csv = Annotated[tuple[str, ...], BeforeValidator(_split_csv)]
Port = Annotated[int, Field(ge=1, le=65535)]
RoutePath = Annotated[str, Field(pattern=r"^/[a-z0-9][a-z0-9.-]*$")]
SigningKey = Annotated[
    SecretStr, BeforeValidator(_required), AfterValidator(_min_secret_length(32))
]

UiFeature = Literal[
    "chat",
    "sources",
    "catalog",
    "review",
    "semantic",
    "insights",
    "forecasts",
    "approvals",
    "admin",
    "evals",
    "infra",
    "configuration",
    "agents",
]

Identifier = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]

SOURCE_ID_PATTERN = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)*$")


def section(prefix: str) -> ConfigDict:
    """Model config for a settings section whose keys are ``<PREFIX><FIELD_NAME>``."""
    return ConfigDict(
        alias_generator=lambda name: f"{prefix}{name.upper()}",
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
        str_min_length=1,
        use_attribute_docstrings=True,
    )


# ------------------------------------------------------------------ sections


class AppSettings(BaseModel):
    model_config = section("APP_")

    env: Literal["dev", "staging", "prod"]
    name: str
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(alias="LOG_LEVEL")


class ApiSettings(BaseModel):
    model_config = section("API_")

    host: str
    port: Port
    base_path: Annotated[str, Field(pattern=r"^(/[a-z0-9][a-z0-9-]*)+$")]
    version: Annotated[str, Field(pattern=r"^v[0-9]+$")]
    cors_origins: Csv
    docs_enabled: bool
    """Serve interactive API docs at ROUTE_DOCS and the schema at ROUTE_OPENAPI."""
    max_body_bytes: PositiveInt
    """The largest request body the API reads; a larger one is refused with 413 before any
    route runs (P10.6, S1). Keep the reverse proxy's limit at or below it."""


class RouteSettings(BaseModel):
    """Route prefixes, mounted under ``API_BASE_PATH/API_VERSION``."""

    model_config = section("ROUTE_")

    config: RoutePath
    auth: RoutePath
    ask: RoutePath
    sessions: RoutePath
    sources: RoutePath
    review: RoutePath
    semantic: RoutePath
    insights: RoutePath
    forecasts: RoutePath
    approvals: RoutePath
    admin: RoutePath
    evals: RoutePath
    health: RoutePath
    mcp: RoutePath
    docs: RoutePath
    openapi: RoutePath

    @model_validator(mode="after")
    def _unique(self) -> Self:
        paths = list(self.model_dump().values())
        duplicates = sorted({p for p in paths if paths.count(p) > 1})
        if duplicates:
            raise ValueError(f"route paths must be unique; duplicated: {', '.join(duplicates)}")
        return self


def _role_map(value: object) -> object:
    """``resource:role=harness_role+harness_role;...`` to a mapping (whitespace ignored)."""
    if not isinstance(value, str):
        return value
    mapping: dict[str, tuple[str, ...]] = {}
    for entry in (e.strip() for e in value.split(";")):
        if not entry:
            continue
        pair, eq, roles = entry.partition("=")
        if not eq:
            raise ValueError(f"{entry!r}: write resource:role=harness_role+harness_role")
        mapping[pair.strip()] = tuple(r.strip() for r in roles.split("+") if r.strip())
    return mapping


RolePair = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._-]*:([a-z0-9][a-z0-9._-]*|\*)$")]


class AuthSettings(BaseModel):
    """Login through the enterprise auth service: it checks the password and names the
    user's ``resource:role`` pairs; the harness keeps the token server side and gives the
    browser only an HttpOnly session cookie (docs/runbook, "How Authentication Works Today").
    Nobody is created in the harness: who may log in, and as what, is ``AUTH_ROLE_MAP``."""

    model_config = section("AUTH_")

    adapter: Literal["enterprise", "memory"]
    """``enterprise``: the HTTP service at the URLs below. ``memory``: logins registered in
    process, for tests only (refused outside APP_ENV=dev)."""
    login_url: OptionalStr
    validate_url: OptionalStr
    logout_url: OptionalStr
    token_header: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]+$")]
    """The header carrying the enterprise token (``ca_token``)."""
    request_timeout_s: PositiveFloat
    role_map: Annotated[
        dict[RolePair, tuple[Role, ...]], BeforeValidator(_role_map), Field(min_length=1)
    ]
    """Enterprise ``resource:role`` (lower case; ``resource:*`` is any role of it) to harness
    roles. A login holding none of these pairs is refused (403)."""
    session_hours: PositiveFloat
    """How long a session is trusted before its token is re-validated (1.5)."""
    session_max_hours: PositiveFloat
    """A session unused this long ends, and the cookie expires after it (24)."""
    cookie_name: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]+$")]
    cookie_secure: bool
    """Send the session cookie over HTTPS only. Required outside APP_ENV=dev."""
    lockout_per_user: PositiveInt
    """Failed logins per user id in the window before further tries are refused (429)."""
    lockout_per_client: PositiveInt
    """Failed logins per client address in the window."""
    lockout_window_s: PositiveInt
    pseudonym_key: SigningKey
    """HMAC key for user ids: ``u:`` + HMAC-SHA256(key, ``enterprise|<login id>``)[:24].
    Logs, audit, conversations and costs hold only this pseudonym."""
    default_db_role: str
    """Database role for app roles with no mapping of their own."""

    @model_validator(mode="after")
    def _urls(self) -> Self:
        if self.adapter == "enterprise":
            missing = [
                f"AUTH_{k.upper()}"
                for k in ("login_url", "validate_url", "logout_url")
                if not getattr(self, k)
            ]
            if missing:
                raise ValueError(f"AUTH_ADAPTER=enterprise needs {', '.join(missing)}")
        return self

    @model_validator(mode="after")
    def _max_outlives_refresh(self) -> Self:
        if self.session_max_hours <= self.session_hours:
            raise ValueError("AUTH_SESSION_MAX_HOURS must be longer than AUTH_SESSION_HOURS")
        return self

    @model_validator(mode="after")
    def _roles_named(self) -> Self:
        empty = [pair for pair, roles in self.role_map.items() if not roles]
        if empty:
            raise ValueError(f"AUTH_ROLE_MAP gives no harness role to {', '.join(empty)}")
        return self


class DbConnection(BaseModel):
    """A database connection as plain properties (no DSN): what a client connects with."""

    model_config = ConfigDict(frozen=True)

    host: str | None
    port: int | None
    """None = the driver's default port."""
    user: str | None
    password: SecretStr | None
    database: str | None
    secure: bool
    """Require TLS."""

    @property
    def configured(self) -> bool:
        return any((self.host, self.port, self.user, self.password, self.database))

    def missing(self, prefix: str) -> list[str]:
        """The required keys (HOST, DATABASE) that are empty, named in full."""
        return [
            f"{prefix}{key}"
            for key, value in (("HOST", self.host), ("DATABASE", self.database))
            if not value
        ]


class StoreSettings(BaseModel):
    """Metadata, memory and vector stores. Adapter names select an adapter package. Database
    connections are plain properties: ``<PREFIX>_HOST``, ``_PORT``, ``_USER``, ``_PASSWORD``,
    ``_DATABASE``, ``_SECURE``."""

    model_config = section("")

    meta_db_adapter: Identifier
    """Store adapter for users and the catalog: ``memory``, or an installed one (``postgres``)."""
    meta_db_host: OptionalStr
    meta_db_port: OptionalPort
    meta_db_user: OptionalStr
    meta_db_password: OptionalSecret
    meta_db_database: OptionalStr
    meta_db_secure: bool
    meta_db_pool_max: PositiveInt
    """Connections in the metadata store pool."""
    meta_db_startup_writes: bool
    """At start-up, register SKILLS_DIR's skill versions and create the AUTH_BOOTSTRAP_ADMIN_*
    administrator (true, for development); or only check the skills are registered and write
    nothing (false, for production, where docs/deployment/sql inserts those rows)."""
    memory_db_host: OptionalStr
    memory_db_port: OptionalPort
    memory_db_user: OptionalStr
    memory_db_password: OptionalSecret
    memory_db_database: OptionalStr
    memory_db_secure: bool
    memory_cache_url: OptionalSecret
    vector_adapter: Identifier
    """Vector store adapter for cards and values: ``memory``, or an installed one (``qdrant``)."""
    vector_url: OptionalStr
    vector_collection_prefix: str
    vector_hybrid: bool
    vector_dense_model: str
    """Embedding model for meaning, e.g. ``BAAI/bge-small-en-v1.5``."""
    vector_sparse_model: str
    """Sparse model for exact words in hybrid search, e.g. ``Qdrant/bm25``."""
    vector_model_cache_dir: str
    """Where embedding models are downloaded once and read from."""
    vector_timeout_s: PositiveInt
    """How long one call to the vector store may take before it fails."""

    def _connection(self, prefix: str) -> DbConnection:
        return DbConnection(
            host=getattr(self, f"{prefix}_host"),
            port=getattr(self, f"{prefix}_port"),
            user=getattr(self, f"{prefix}_user"),
            password=getattr(self, f"{prefix}_password"),
            database=getattr(self, f"{prefix}_database"),
            secure=getattr(self, f"{prefix}_secure"),
        )

    @property
    def meta_db(self) -> DbConnection:
        """The metadata database (users, catalog, audit)."""
        return self._connection("meta_db")

    @property
    def memory_db(self) -> DbConnection:
        """The memory event log database; unconfigured = in-memory fake."""
        return self._connection("memory_db")

    @model_validator(mode="after")
    def _meta_db_matches_adapter(self) -> Self:
        meta = self.meta_db
        if self.meta_db_adapter == "memory":
            if meta.configured:
                raise ValueError(
                    "META_DB_HOST/PORT/USER/PASSWORD/DATABASE are set but META_DB_ADAPTER=memory "
                    "would ignore them"
                )
        elif missing := meta.missing("META_DB_"):
            raise ValueError(
                f"META_DB_ADAPTER={self.meta_db_adapter} needs {' and '.join(missing)}"
            )
        memory = self.memory_db
        if memory.configured and (missing := memory.missing("MEMORY_DB_")):
            raise ValueError(f"the memory event log database needs {' and '.join(missing)}")
        return self


class CelerySettings(BaseModel):
    model_config = section("CELERY_")

    broker_url: OptionalSecret
    result_backend: OptionalSecret
    default_queue: str
    queues: Csv
    task_time_limit_s: PositiveInt
    """A background task running longer than this is stopped."""
    worker_concurrency: PositiveInt
    """Tasks each worker runs at once."""
    timezone: str
    """IANA zone Beat reads the ``*_CRON`` schedules in, e.g. ``UTC`` or ``Asia/Kolkata``."""


LlmAdapterName = Literal["anthropic", "openai_compat"]
"""``anthropic``: the Messages API. ``openai_compat``: any server speaking OpenAI's chat
completions API (llama.cpp's llama-server, vLLM, Ollama, LM Studio...)."""


class LlmSettings(BaseModel):
    model_config = section("LLM_")

    mode: Literal["live", "record", "replay", "fake"]
    small_adapter: LlmAdapterName
    small_model: OptionalStr
    small_base_url: OptionalStr
    """``openai_compat`` only: the server's OpenAI-compatible base, ending in ``/v1``."""
    frontier_adapter: LlmAdapterName
    frontier_model: OptionalStr
    frontier_base_url: OptionalStr
    api_key: OptionalSecret
    """Anthropic's key (``anthropic`` tiers)."""
    local_api_key: OptionalSecret
    """``openai_compat`` tiers: the bearer key the server expects (llama-server --api-key);
    None when it needs none."""
    timeout_s: PositiveInt
    """How long one model call may take before it is abandoned."""
    max_retries: Annotated[int, Field(ge=0)]
    """Retries on rate limits, server errors and dropped connections."""
    frontier_refusal_fallback: bool
    """Anthropic only: a refused frontier call is re-run on the model Anthropic recommends."""
    replay_dir: str

    @model_validator(mode="after")
    def _live_needs_credentials(self) -> Self:
        if self.mode in ("live", "record"):
            needed: list[tuple[str, object]] = [
                ("LLM_SMALL_MODEL", self.small_model),
                ("LLM_FRONTIER_MODEL", self.frontier_model),
            ]
            if "anthropic" in (self.small_adapter, self.frontier_adapter):
                needed.append(("LLM_API_KEY", self.api_key))
            if self.small_adapter == "openai_compat":
                needed.append(("LLM_SMALL_BASE_URL", self.small_base_url))
            if self.frontier_adapter == "openai_compat":
                needed.append(("LLM_FRONTIER_BASE_URL", self.frontier_base_url))
            missing = [key for key, value in needed if value is None]
            if missing:
                raise ValueError(f"LLM_MODE={self.mode} needs {', '.join(missing)}")
        return self


class IngestSettings(BaseModel):
    """Knowledge ingestion (P1). Later P1 tasks add sampling, thresholds and the schedule."""

    model_config = section("INGEST_")

    connect_timeout_s: PositiveInt
    """Upper bound on a source connection test."""
    profile_top_k: PositiveInt
    """Frequent values kept per column profile (feeds the value index, P2.9)."""
    sample_rows: PositiveInt
    """Rows sampled per object when profiling."""
    status_max_distinct: PositiveInt
    """A column with more distinct values than this is not treated as a status."""
    value_max_distinct: PositiveInt
    """String columns with at most this many distinct values go in the value index (P2.9)."""
    glossary_file: OptionalStr
    """The column glossary (YAML): the organisation's own words and the group each means;
    empty for none."""
    exclude_tables: Csv
    """Glob patterns (case-insensitive) for tables ingestion skips, matched against the name
    and ``database.name``: test, backup and temp copies, e.g. ``*_test,*_bkp,*_temp``."""
    group_min_confidence: Annotated[float, Field(ge=0.0, le=1.0)]
    """Rule-based column groups below this confidence are left for LLM enrichment."""
    overlap_sample_rows: PositiveInt
    """Child rows sampled when checking a relationship's value overlap."""
    overlap_min_ratio: Annotated[float, Field(ge=0.0, le=1.0)]
    """Below this share of child values found in the parent, a relationship is demoted."""
    relationship_min_confidence: Annotated[float, Field(ge=0.0, le=1.0)]
    """Inferred relationships below this confidence are not proposed."""
    query_log_lookback_days: PositiveInt
    """How far back the query log is read for observed joins."""
    query_log_limit: PositiveInt
    """At most this many logged statements are read per run."""
    enrich_batch_columns: PositiveInt
    """Columns per enrichment request; larger objects are split, smaller ones packed."""
    enrich_sample_values: NonNegativeInt
    """Frequent values per column sent to the LLM as examples (0 sends none)."""
    enrich_max_tokens: PositiveInt
    """Output token limit of one enrichment request."""
    schedule_cron: OptionalStr
    """When Beat ingests every registered source (five cron fields); empty = no schedule."""
    conf_high: Annotated[float, Field(ge=0.0, le=1.0)]
    """At or above this confidence, a low-impact artifact is accepted without review (P2.2)."""
    conf_low: Annotated[float, Field(ge=0.0, le=1.0)]
    """Below this confidence, a low-impact artifact is hidden; between the two, provisional."""
    impact_cut: Annotated[float, Field(ge=0.0)]
    """At or above this impact, an artifact goes to review whatever its confidence."""
    spotcheck_rate: Annotated[float, Field(ge=0.0, le=1.0)]
    """Share of would-be auto-accepted artifacts sent to review as spot checks (P2.4)."""
    target_precision: Annotated[float, Field(gt=0.0, le=1.0)]
    """Recalibration: the share of auto-accepted artifacts people must agree with."""
    hide_precision: Annotated[float, Field(ge=0.0, lt=1.0)]
    """Recalibration: below CONF_LOW, people agree with at most this share."""
    recalibration_min_samples: PositiveInt
    """Recalibration recommends nothing from fewer reviewed decisions than this."""
    recalibration_cron: OptionalStr
    """When Beat writes a recalibration report per source (five cron fields); empty = off."""

    @field_validator("recalibration_cron")
    @classmethod
    def _recalibration_five_fields(cls, value: str | None) -> str | None:
        if value is not None and len(value.split()) != 5:
            raise ValueError("needs 5 cron fields: minute hour day-of-month month day-of-week")
        return value

    @model_validator(mode="after")
    def _confidence_bands(self) -> Self:
        if self.conf_low > self.conf_high:
            raise ValueError(
                f"INGEST_CONF_LOW={self.conf_low} must not exceed INGEST_CONF_HIGH={self.conf_high}"
            )
        return self

    @field_validator("schedule_cron")
    @classmethod
    def _five_fields(cls, value: str | None) -> str | None:
        if value is not None and len(value.split()) != 5:
            raise ValueError("needs 5 cron fields: minute hour day-of-month month day-of-week")
        return value


class SemanticSettings(BaseModel):
    """The semantic layer (P2)."""

    model_config = section("SEMANTIC_")

    store_dir: str
    """Directory of the semantic store's YAML files (``<source>/<entity>.yaml``,
    ``vocabulary.yaml``): the source of truth, reviewed like code."""
    engine: Literal["cube", "native"]
    """What compiles metric questions: Cube Core from the generated model, or the harness's
    own compiler."""
    draft_lookback_days: PositiveInt
    """Metric drafting (P2.6): how far back a source's query log is read."""
    draft_log_limit: PositiveInt
    """Logged statements read per drafting run."""
    draft_min_statements: PositiveInt
    """An aggregate is drafted once this many logged statements computed it."""
    draft_max_new: PositiveInt
    """New drafts written per run (most-used first); the rest wait for the next run."""
    draft_batch: PositiveInt
    """Candidates named in one LLM request."""
    draft_max_tokens: PositiveInt
    """Output token limit of one drafting request."""
    draft_schedule_cron: OptionalStr
    """When Beat drafts metrics from every registered source's log; empty = no schedule."""

    @field_validator("draft_schedule_cron")
    @classmethod
    def _draft_five_fields(cls, value: str | None) -> str | None:
        if value is not None and len(value.split()) != 5:
            raise ValueError("needs 5 cron fields: minute hour day-of-month month day-of-week")
        return value


class QuerySettings(BaseModel):
    """The query plane (P3)."""

    model_config = section("QUERY_")

    max_rows: PositiveInt
    """The most rows an answer returns."""
    max_question_chars: PositiveInt
    """Longer questions are refused by the input guard (P3.2)."""
    router_max_tokens: PositiveInt
    """Output budget of the router's small-model call (P3.2)."""
    ir_max_tokens: PositiveInt
    """Output budget of each IR generation call (P3.4)."""
    delta_max_tokens: PositiveInt
    """Output budget of each follow-up delta call (P3.9)."""
    repair_max: NonNegativeInt
    """Extra model turns that fix what a validator found: IR generation (P3.4), and L2's SQL
    after its code fixes (P5.2)."""
    timezone: str
    """IANA zone for "today", day boundaries and time buckets (P3.5), e.g. Asia/Kolkata."""
    max_rows_scanned: PositiveInt
    """Queries EXPLAIN says would read more rows are refused (P3.6)."""
    summary_top_n: PositiveInt
    """Highest and lowest groups the summary names per metric (P3.7)."""
    chart_max_bars: PositiveInt
    """More categories than this are shown as a table, not a bar chart (P3.7)."""
    chart_max_series: PositiveInt
    """More lines or bar series than this are shown as a table (P3.7)."""
    chart_label_chars: PositiveInt
    """Bars turn horizontal when a category label is longer than this (P3.7)."""
    compose_max_tokens: PositiveInt
    """Output budget of the answer composer's call (P3.8)."""
    compose_repair_max: NonNegativeInt
    """Extra composer turns when the output guard finds numbers the facts don't support."""
    compose_preview_rows: PositiveInt
    """Result rows the composer sees besides the computed facts."""
    number_grouping: Literal["international", "indian"]
    """Digit grouping in answers: 1,234,567 or 12,34,567."""
    currency_symbol: OptionalStr
    """Written before money in answers (empty: none)."""
    l2_enabled: bool
    """Answer L2 questions with SQL written for them (P5.1); off: they close as not available."""
    l2_max_tokens: PositiveInt
    """Output budget of each L2 SQL generation call (frontier tier)."""
    l2_schema_max_tables: PositiveInt
    """Tables the pruned schema shows the SQL generator; it may read only those."""
    l2_schema_max_columns: PositiveInt
    """Columns shown per table in the pruned schema (the semantic model's first)."""
    l2_timeout_s: PositiveFloat
    """How long an L2 query may run on the source."""

    @field_validator("timezone")
    @classmethod
    def _zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(f"unknown time zone {value!r}") from exc
        return value


_SKILL_PIN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*@\d+\.\d+\.\d+$")


class SkillsSettings(BaseModel):
    """Agent skills in SKILLS_DIR; only the pinned version of each loads (P3.4, P9)."""

    model_config = section("SKILLS_")

    dir: str
    pinned: Csv
    promote_metric: Annotated[str, Field(min_length=1)]
    """The eval score a candidate may not be worse on than the active version (P9.1)."""
    promote_tolerance: Annotated[float, Field(ge=0)]
    """How much worse on that score still promotes."""

    @field_validator("pinned")
    @classmethod
    def _pins(cls, pins: tuple[str, ...]) -> tuple[str, ...]:
        if bad := [p for p in pins if not _SKILL_PIN.match(p)]:
            raise ValueError(f"pins must be name@major.minor.patch: {', '.join(bad)}")
        names = [p.split("@")[0] for p in pins]
        if twice := sorted({n for n in names if names.count(n) > 1}):
            raise ValueError(f"skills pinned twice: {', '.join(twice)}")
        return pins


class InfraSettings(BaseModel):
    """The Infra page's connectivity checks (GET admin/infra)."""

    model_config = section("INFRA_")

    probe_timeout_s: PositiveFloat
    """Each component's check gives up after this; all run at once, so the page waits
    about this long at most."""


class EvalSettings(BaseModel):
    """Golden sets and the eval runner (P3.12)."""

    model_config = section("EVAL_")

    golden_set: str
    """The golden set file the runner uses by default."""
    baseline_file: OptionalStr
    """The baseline numbers of the system being replaced, measured by hand."""
    report_dir: str
    max_cost: Annotated[Decimal, Field(gt=0)]
    """Live and record runs stop before a case that would start past this (USD)."""
    sample: PositiveInt
    """Cases in the quick sample (``--sample``), spread across the set."""
    agent_set: Annotated[str, Field(min_length=1)]
    """The agents' golden cases (P9.8): trajectory checks and cost per answer."""
    agent_recordings: Annotated[str, Field(min_length=1)]
    """One recording per agent case (every model call of its run), for replay."""
    agent_sample: PositiveInt
    """Agent cases in the live sample, at least one per agent."""


class InsightsSettings(BaseModel):
    """Findings (P7): how the inbox ranks them, and the one currency their impact is in."""

    model_config = section("INSIGHTS_")

    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    """ISO 4217 code every finding's impact is in (a finding in another is refused)."""
    rank_half_life_h: PositiveFloat
    """A finding's rank halves every this many hours since it was last found."""
    rules_dir: Annotated[str, Field(min_length=1)]
    """Invariant rules (P7.2): every ``*.yaml`` here; checked when loaded."""
    db_role: Annotated[str, Field(min_length=1)]
    """The database role the sweep's queries run under."""
    monitors_file: Annotated[str, Field(min_length=1)]
    """Anomaly monitors (P7.3): the metrics watched, by segment and period."""
    digest_max_items: PositiveInt
    """The most findings one digest carries (P7.9)."""
    schedule_cron: OptionalStr
    """When Beat runs the insights sweep (P7.10; five cron fields); empty = no schedule."""

    @field_validator("schedule_cron")
    @classmethod
    def _five_fields(cls, value: str | None) -> str | None:
        if value is not None and len(value.split()) != 5:
            raise ValueError("needs 5 cron fields: minute hour day-of-month month day-of-week")
        return value

    narrate_max_tokens: PositiveInt
    """Output budget of one narration (P7.8)."""
    narrate_cache_ttl_s: PositiveInt
    """How long a model-written narration is reused while its finding is unchanged."""
    narrate_repair_max: NonNegativeInt
    """Times a narration with unsupported numbers is sent back before the template is used."""
    evidence_tolerance: Annotated[float, Field(ge=0, lt=1)]
    """Re-validated evidence (P7.6) within this relative difference counts as the same."""
    growth_file: Annotated[str, Field(min_length=1)]
    """Growth detectors (P7.5): peer benchmarks, basket affinity, cohort and channel shifts."""


class ForecastSettings(BaseModel):
    """Forecasts of certified metrics (P8)."""

    model_config = section("FORECAST_")

    series_file: Annotated[str, Field(min_length=1)]
    """What is forecast (P8.1): each certified metric, its grain, history and hierarchy."""
    db_role: Annotated[str, Field(min_length=1)]
    """The database role the forecast runner's queries run under."""
    max_series: PositiveInt
    """The most series (nodes across every level) one spec may build; a level past it is
    left out with the deeper ones."""
    coherence_tolerance: Annotated[float, Field(ge=0, lt=1)]
    """Levels whose children's sum differs from their parent by more than this share in a
    period are noted (reconciliation, P8.4, will move them)."""
    models: Annotated[
        tuple[Literal["seasonal_naive", "ets", "arima", "gbm"], ...],
        BeforeValidator(_split_csv),
        Field(min_length=1),
    ]
    """The model set (P8.2), in order; seasonal_naive is the baseline the others must beat."""
    intervals: Annotated[
        tuple[Annotated[int, Field(gt=0, lt=100)], ...], BeforeValidator(_split_csv)
    ]
    """Prediction interval levels in percent, e.g. 80,95."""
    simulations: NonNegativeInt
    """Simulated paths behind each model's intervals (0: no intervals)."""
    seed: int
    """Seeds the simulations, so the same history always gives the same intervals."""
    arima_max_order: Annotated[int, Field(ge=0, le=4)]
    """Largest AR and MA order ARIMA tries."""
    gbm_rounds: PositiveInt
    """Trees in the gradient-boosting model."""
    gbm_depth: Annotated[int, Field(ge=1, le=6)]
    """Depth of each tree."""
    gbm_learning_rate: Annotated[float, Field(gt=0, le=1)]
    """How much of each tree's correction is kept."""
    horizon_days: PositiveInt
    """How far ahead to forecast, in days; turned into whole periods per series (90: 13
    weeks, 3 months)."""
    backtest_folds: PositiveInt
    """Rolling-origin folds per series (P8.3); fewer when the history is short."""
    backtest_min_train: Annotated[int, Field(ge=3)]
    """Periods every backtest fold trains on at least."""
    publish_margin: Annotated[float, Field(ge=0, lt=1)]
    """A model is published only if its backtest MASE beats the baseline's by this share;
    otherwise the baseline is published, flagged (P8.5)."""
    scenario_max_adjustments: PositiveInt
    """The most adjustments one scenario may make (P8.6)."""
    explain_max_tokens: PositiveInt
    """Output budget of one forecast explanation (P8.7, small model)."""
    explain_repair_max: NonNegativeInt
    """Times an explanation with unsupported numbers or no interval is sent back before the
    template is used."""
    explain_cache_ttl_s: PositiveInt
    """How long a model-written explanation is reused while its forecast is unchanged."""
    schedule_cron: OptionalStr
    """When Beat runs the forecasts (P8.8; five cron fields, on the forecast queue); empty =
    no schedule."""

    @field_validator("schedule_cron")
    @classmethod
    def _five_fields(cls, value: str | None) -> str | None:
        if value is not None and len(value.split()) != 5:
            raise ValueError("needs 5 cron fields: minute hour day-of-month month day-of-week")
        return value

    reconcile_method: Literal["wls_var", "structural", "ols", "bottom_up"]
    """How forecasts are made to add up the hierarchy (P8.4): wls_var moves the forecasts
    with the largest backtest error most."""

    @model_validator(mode="after")
    def _baseline_in_set(self) -> Self:
        if "seasonal_naive" not in self.models:
            raise ValueError("FORECAST_MODELS must include seasonal_naive, the baseline")
        return self


class DeliverySettings(BaseModel):
    """Where approved insights go (P7.9): digests to people, findings to the tracker."""

    model_config = section("DELIVERY_")

    adapter: Literal["outbox", "memory"]
    """``outbox`` writes each delivery as a JSON file under DELIVERY_OUTBOX_DIR (dev, test);
    ``memory`` keeps them in the process (tests). Email and tracker adapters come later."""
    outbox_dir: Annotated[str, Field(min_length=1)]
    recipient_domains: Annotated[tuple[str, ...], BeforeValidator(_split_csv)] = ()
    """Email domains a digest may go to (``example.com``); empty: any."""


class LayaSettings(BaseModel):
    """Laya's verdicts (P7.7): the rules, and the thresholds each domain's Domain Head may
    override for their domain."""

    model_config = section("LAYA_")

    rules_dir: Annotated[str, Field(min_length=1)]
    """Every ``*.yaml`` here, in name order; checked when loaded."""
    min_sample: NonNegativeInt
    """Default records behind a finding's evidence below which a person should look."""
    max_freshness_h: PositiveFloat
    """Default hours after which evidence is too old to act on unseen."""
    min_confidence: Annotated[float, Field(ge=0, le=1)]
    """Default detector confidence below which a person should look."""


class OrchestrationSettings(BaseModel):
    """Where tasks run (P6.7): ``in_process``, or an installed adapter (``hermes`` in dev,
    P6.8; Scion in production, P10)."""

    model_config = section("ORCH_")

    interactive: Identifier
    """Tasks someone waits on (L3 questions)."""
    background: Identifier
    """Scheduled and long-running tasks (sweeps, investigations)."""
    max_concurrent: PositiveInt
    """In-process tasks running at once; the rest wait queued."""
    tool_units: PositiveInt
    """A task's tool budget when its envelope sets none (capped at its submitter's)."""
    board_size: PositiveInt
    """Tasks the task board keeps, newest first (finished ones drop off first)."""
    worker_poll_ms: PositiveInt
    """With ``worker`` (P10.9): how often the API reads a worker's task while waiting on it,
    and how often the worker looks for a cancel request."""
    worker_max_attempts: PositiveInt
    """With ``worker``: runs a task gets in all when workers are cut off mid-task (a restart,
    a lost worker); past that it fails, saying so."""
    overdue_grace_s: PositiveFloat
    """How long past its deadline a task with no recorded end is taken to be cut off (its
    process stopped mid-run) and recorded as failed."""


class AgentSettings(BaseModel):
    """The agent runtime loop (P9.3): how it stops. Each agent's own budget (steps, tokens,
    deadline) comes with its task's envelope."""

    model_config = section("AGENT_")

    breaker_failures: PositiveInt
    """Failures in a row (a tool refused or failed, an unusable model answer) that stop a task."""
    repeat_limit: PositiveInt
    """Times the same tool call with the same arguments may run before the task is stopped."""
    chars_per_token: Annotated[float, Field(gt=0)]
    """For estimating whether the next turn's prompt fits in what is left of the budget."""
    observation_chars: PositiveInt
    """A tool result longer than this is cut before the model sees it."""
    final_reserve_tokens: PositiveInt
    """Input tokens that must be left for a wrap-up turn when a task is stopped early; with
    fewer, its partial answer is assembled from what it found."""
    deadline_margin_s: Annotated[float, Field(ge=0)]
    """No turn starts this close to a task's deadline."""
    delegate_wait_s: Annotated[float, Field(gt=0)]
    """The longest an agent's child task (P9.6) may run when the parent has no deadline;
    with one, the child ends before it."""
    l3_enabled: bool
    """Whether L3 questions go to the Analyst (P9.4); off, the lane says it isn't available
    (the golden-set evals run with it off)."""
    poll_interval_s: Annotated[float, Field(gt=0)]
    """How often a chat waiting on an agent (L3) checks for its notes and its answer."""
    analyst_max_steps: PositiveInt
    """The Analyst's turns per investigation (P9.4)."""
    analyst_max_input_tokens: PositiveInt
    """Input tokens one investigation may use, summed over its turns."""
    analyst_max_output_tokens: PositiveInt
    """Output tokens one investigation may use."""
    analyst_turn_max_tokens: PositiveInt
    """Output budget of one Analyst turn."""
    analyst_tool_units: PositiveInt
    """Tool units one investigation may spend at the gateway."""
    analyst_deadline_s: Annotated[float, Field(gt=0)]
    """How long one investigation may run."""
    advisor_max_steps: PositiveInt
    """The Growth Advisor's turns per request for advice (P9.5)."""
    advisor_max_input_tokens: PositiveInt
    """Input tokens one request for advice may use."""
    advisor_max_output_tokens: PositiveInt
    """Output tokens one request for advice may use."""
    advisor_turn_max_tokens: PositiveInt
    """Output budget of one Growth Advisor turn (its final JSON answer must fit)."""
    advisor_tool_units: PositiveInt
    """Tool units one request for advice may spend at the gateway."""
    advisor_deadline_s: Annotated[float, Field(gt=0)]
    """How long one request for advice may run."""
    steward_max_steps: PositiveInt
    """The Metadata Steward's turns per run over a source's leftovers (P9.7)."""
    steward_max_input_tokens: PositiveInt
    """Input tokens one Steward run may use."""
    steward_max_output_tokens: PositiveInt
    """Output tokens one Steward run may use."""
    steward_turn_max_tokens: PositiveInt
    """Output budget of one steward turn (its final JSON proposals must fit)."""
    steward_tool_units: PositiveInt
    """Tool units one Steward run may spend at the gateway."""
    steward_deadline_s: Annotated[float, Field(gt=0)]
    """How long one Steward run may take."""
    steward_max_proposals: PositiveInt
    """The most proposals one steward run may return; a longer answer is sent back."""


class GovernanceSettings(BaseModel):
    """The tool gateway (P6.2): every agent-facing tool call goes through it."""

    model_config = section("GOV_")

    delegation_max_depth: NonNegativeInt
    """How many times a token may be delegated (user -> agent -> sub-agent is 2); 0 allows
    no delegation at all."""
    policy_file: Annotated[str, Field(min_length=1)]
    """The policy (P6.3): who may call which tool with which arguments, who sees which
    sensitive field. Checked against the tools when the app starts."""
    default: Literal["deny", "allow"]
    """What happens when no policy rule matches a call. Production accepts only deny."""
    token_signing_key: SigningKey
    """Signs tool tokens (P6.4)."""
    token_algorithm: Literal["HS256", "HS384", "HS512"]
    token_ttl_s: PositiveInt
    """How long a tool token lives unless its issuer asks for less (or more, up to the max)."""
    token_max_ttl_s: PositiveInt
    """The longest a tool token may live; revocations and the kill switch are kept this long."""

    approval_ttl_s: PositiveInt
    """How long a held call waits for a decision before it expires (P6.5)."""
    approver_roles: Annotated[tuple[Role, ...], BeforeValidator(_split_csv), Field(min_length=1)]
    """Roles that may approve or reject held calls (never one's own, nor one's agent's)."""

    @model_validator(mode="after")
    def _ttls(self) -> Self:
        if self.token_ttl_s > self.token_max_ttl_s:
            raise ValueError("GOV_TOKEN_TTL_S must not exceed GOV_TOKEN_MAX_TTL_S")
        return self


class CacheSettings(BaseModel):
    """The semantic and result caches (P3.10), in the cache store (Redis with
    MEMORY_CACHE_URL, else in memory)."""

    model_config = section("CACHE_")

    ttl_s: PositiveInt
    """How long an answer or a result is reused at most."""
    key_prefix: str
    """Namespace of every cache key, so the cache can share a Redis with Celery."""


class RetrievalSettings(BaseModel):
    """Hierarchical retrieval for IR generation (P3.3): domains, then entities, then members,
    with a token budget per stage that together stay within the total."""

    model_config = section("RETRIEVAL_")

    top_domains: PositiveInt
    """Domains searched first; entities and members are searched within them too."""
    top_k: PositiveInt
    """Hits per search at the entity and member levels."""
    max_entities: PositiveInt
    """Entities shown at most (plus a bridge when needed), best ranked first."""
    value_top_k: PositiveInt
    """Value matches ("Pune" -> customers.city) kept per question."""
    token_budget: PositiveInt
    """The most tokens retrieval hands to IR generation."""
    budget_domains: PositiveInt
    """Tokens for domain cards; the per-stage budgets together stay within the token budget."""
    budget_entities: PositiveInt
    """Tokens for entity cards."""
    budget_members: PositiveInt
    """Tokens for metric and dimension cards."""
    budget_values: PositiveInt
    """Tokens for matched values."""
    budget_joins: PositiveInt
    """Tokens for join paths."""
    chars_per_token: Annotated[float, Field(gt=0)]
    """For estimating tokens without a tokenizer; lower is more conservative."""

    @model_validator(mode="after")
    def _stages_fit(self) -> Self:
        stages = (
            self.budget_domains
            + self.budget_entities
            + self.budget_members
            + self.budget_values
            + self.budget_joins
        )
        if stages > self.token_budget:
            raise ValueError(
                f"RETRIEVAL_BUDGET_* add up to {stages}, more than "
                f"RETRIEVAL_TOKEN_BUDGET={self.token_budget}"
            )
        return self

    """The most rows an answer returns; an IR asking for more is refused (P3.1)."""


class CubeSettings(BaseModel):
    """Cube Core (P2.12 spike, P2.13 generator, P3.5 compiler)."""

    model_config = section("CUBE_")

    api_url: OptionalStr
    """Cube's REST API, e.g. ``http://127.0.0.1:4000``; empty while nothing queries Cube."""
    api_secret: OptionalSecret
    """Signs the JWTs that carry each request's security context (CUBEJS_API_SECRET)."""
    api_path: str
    """Cube's REST API base path (Cube's default ``/cubejs-api/v1``)."""
    model_dir: str
    """Where the Cube model is generated from the semantic store; never edited by hand."""
    timeout_s: PositiveInt
    """How long one Cube request may take."""


class ObservabilitySettings(BaseModel):
    model_config = section("")

    otel_service_name: str
    otel_exporter_otlp_endpoint: OptionalStr
    otel_exporter_otlp_headers: OptionalSecret
    """Comma-separated ``key=value`` headers for the collector, e.g. an auth token."""
    trace_sample_rate: Annotated[float, Field(ge=0.0, le=1.0)]
    """Share of new traces kept (0 to 1); child spans follow their parent."""
    llm_prices_file: str
    """TOML price table used to cost LLM usage."""
    cost_daily_budget: Annotated[Decimal, Field(ge=0)]
    """Billed LLM spend a day (price-table currency) the alerts measure against; 0 = none
    (P10.5)."""
    cost_user_daily_budget: Annotated[Decimal, Field(ge=0)]
    """The same, for each user's own spend; 0 = none."""
    cost_alert_thresholds: Annotated[
        tuple[Annotated[float, Field(gt=0, le=10)], ...],
        BeforeValidator(_split_csv),
        Field(min_length=1),
    ]
    """Shares of a budget that raise an alert when spend reaches them, e.g. ``0.5,0.8,1``;
    each fires once a day per budget."""
    cost_retention_days: PositiveInt
    """How long the shared spend counters and alert marks are kept (the per-call cost
    records stay in the event store)."""


class UiSettings(BaseModel):
    """Served to the React app at runtime (runtime-config.json and ROUTE_CONFIG)."""

    model_config = section("UI_")

    app_title: str
    """The app's name: browser tab, sign-in screen and sidebar."""
    app_tagline: str
    """Under the title on the sign-in page and in the sidebar; empty for none."""
    features: Annotated[tuple[UiFeature, ...], BeforeValidator(_split_csv)]
    theme: str
    default_locale: Annotated[str, Field(pattern=r"^[a-z]{2,3}(-[A-Z]{2})?$")]
    """BCP 47 locale for dates and numbers, e.g. en-IN."""
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    """ISO 4217 code money is shown in, e.g. INR."""
    stream_transport: Literal["sse", "websocket"]
    poll_interval_ms: PositiveInt
    """How often pages refresh what may have changed (lists, status, the Infra page)."""
    progress_poll_ms: PositiveInt
    """How often a page checks on work it is showing progress for (an index rebuild)."""
    page_size: PositiveInt
    """Rows per page in lists and tables."""
    chart_renderer: Literal["chartjs", "uplot"]
    """The chart library answers are drawn with."""
    table_virtualize_after: PositiveInt
    """Result tables longer than this render only the rows on screen."""


class UiRouteSettings(BaseModel):
    """Browser paths of the web app's pages: one per feature, plus the status page."""

    model_config = section("UI_ROUTE_")

    status: RoutePath
    login: RoutePath
    account: RoutePath
    """Change password (forced when the account must change it)."""
    chat: RoutePath
    sources: RoutePath
    catalog: RoutePath
    review: RoutePath
    semantic: RoutePath
    insights: RoutePath
    forecasts: RoutePath
    approvals: RoutePath
    admin: RoutePath
    evals: RoutePath
    infra: RoutePath
    """Connectivity of every component (admins)."""
    configuration: RoutePath
    """Tunable settings kept in the metadata store (admins)."""
    agents: RoutePath
    """The agents and a timeline of their tasks (admins)."""

    @model_validator(mode="after")
    def _unique(self) -> Self:
        paths = list(self.model_dump().values())
        duplicates = sorted({p for p in paths if paths.count(p) > 1})
        if duplicates:
            raise ValueError(f"UI route paths must be unique; duplicated: {', '.join(duplicates)}")
        return self


class SourceSettings(BaseModel):
    """One ``SOURCE__<ID>__<FIELD>`` block per id in ``SOURCE_IDS``: plain connection
    properties, like any database client takes. Empty values mean "not set"; each adapter
    says which it needs."""

    model_config = section("")

    adapter: str
    host: OptionalStr
    port: OptionalPort
    """Empty = the adapter's default port (ClickHouse: 8123, or 8443 with SECURE)."""
    user: OptionalStr
    password: OptionalSecret
    database: Csv
    """One or more databases, comma-separated; the first is the default. Empty = none set."""
    secure: bool
    """Connect over TLS."""
    role: OptionalStr
    """The database role the harness itself connects as (ingestion, EXPLAIN)."""
    query_roles: Csv
    """Database roles users may query this source as through the semantic layer, besides
    ``role`` (P3.7); each needs its own database user for the compiler (Cube:
    CUBE_ROLE_PASSWORD__<role>). Empty = only ``role``."""
    analytics_route: OptionalStr

    @model_validator(mode="after")
    def _memory_takes_no_connection(self) -> Self:
        if self.adapter == "memory":
            given = [k for k in ("host", "port", "user", "password") if getattr(self, k)]
            if given or self.database:
                keys = ", ".join(
                    k.upper() for k in [*given, *(["database"] if self.database else [])]
                )
                raise ValueError(f"the memory adapter takes no connection properties ({keys} set)")
        return self


# ------------------------------------------------------------------ root


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    app: AppSettings
    api: ApiSettings
    routes: RouteSettings
    auth: AuthSettings
    stores: StoreSettings
    celery: CelerySettings
    llm: LlmSettings
    ingest: IngestSettings
    semantic: SemanticSettings
    cube: CubeSettings
    query: QuerySettings
    retrieval: RetrievalSettings
    cache: CacheSettings
    evals: EvalSettings
    governance: GovernanceSettings
    orchestration: OrchestrationSettings
    agent: AgentSettings
    insights: InsightsSettings
    laya: LayaSettings
    forecast: ForecastSettings
    delivery: DeliverySettings
    skills: SkillsSettings
    observability: ObservabilitySettings
    infra: InfraSettings
    ui: UiSettings
    ui_routes: UiRouteSettings
    sources: dict[str, SourceSettings]

    @model_validator(mode="after")
    def _sources_consistent(self) -> Self:
        for source_id, source in self.sources.items():
            if not SOURCE_ID_PATTERN.match(source_id):
                raise ValueError(f"source id {source_id!r} must be lower_snake_case")
            route = source.analytics_route
            if route is not None and (route == source_id or route not in self.sources):
                raise ValueError(
                    f"SOURCE__{source_id.upper()}__ANALYTICS_ROUTE must name another id in "
                    f"SOURCE_IDS, got {route!r}"
                )
        return self

    @model_validator(mode="after")
    def _production_rules(self) -> Self:
        if self.app.env == "prod" and self.llm.mode != "live":
            raise ValueError("APP_ENV=prod requires LLM_MODE=live")
        if self.app.env == "prod" and self.governance.default != "deny":
            raise ValueError("APP_ENV=prod requires GOV_DEFAULT=deny")
        if self.app.env == "prod" and self.stores.memory_cache_url is None:
            raise ValueError(
                "APP_ENV=prod requires MEMORY_CACHE_URL: tool budgets, token revocations "
                "and the kill switch must be shared by every process"
            )
        if self.app.env != "dev" and self.auth.adapter == "memory":
            raise ValueError("AUTH_ADAPTER=memory is for tests: APP_ENV=dev only")
        if self.app.env != "dev" and not self.auth.cookie_secure:
            raise ValueError("APP_ENV=staging/prod requires AUTH_COOKIE_SECURE=true")
        if self.app.env == "prod":
            plain = [
                f"AUTH_{k.upper()}"
                for k in ("login_url", "validate_url", "logout_url")
                if (getattr(self.auth, k) or "").startswith("http://")
            ]
            if plain:
                raise ValueError(
                    f"APP_ENV=prod: passwords and tokens would cross plain HTTP: {', '.join(plain)}"
                )
        if self.app.env == "prod":
            missing = self._unset_secrets()
            if missing:
                raise ValueError(
                    "APP_ENV=prod: secrets the configuration uses are not set: "
                    + ", ".join(missing)
                )
        return self

    def _unset_secrets(self) -> list[str]:
        """Secrets a configured connection needs (P10.4): a database or Cube in use without
        its secret would only fail on first use, so production refuses to start instead."""
        missing: list[str] = []
        for prefix, db in (
            ("META_DB_", self.stores.meta_db),
            ("MEMORY_DB_", self.stores.memory_db),
        ):
            if db.configured and db.password is None:
                missing.append(f"{prefix}PASSWORD")
        for source_id, source in self.sources.items():
            if source.adapter != "memory" and source.host and source.password is None:
                missing.append(f"SOURCE__{source_id.upper()}__PASSWORD")
        if self.cube.api_url and self.cube.api_secret is None:
            missing.append("CUBE_API_SECRET")
        return missing


SECTIONS: dict[str, type[BaseModel]] = {
    name: field.annotation  # type: ignore[misc]
    for name, field in Settings.model_fields.items()
    if name != "sources"
}
