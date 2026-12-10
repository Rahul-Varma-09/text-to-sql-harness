"""What the Configuration page may change: tunable settings in categories. Connections,
secrets, file paths, adapters and routes are deployment wiring and stay in ``.env``."""

import re
import types
import typing
from collections.abc import Sequence
from decimal import Decimal
from typing import Literal

import annotated_types
from pydantic import BaseModel, ConfigDict

from harness.config import KEY_FIELDS, KeyField

SettingKind = Literal["integer", "number", "boolean", "choice", "list", "schedule", "text"]


class SettingSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    label: str
    description: str
    kind: SettingKind
    options: tuple[str, ...] = ()
    """``choice``: the values allowed."""
    minimum: float | None = None
    exclusive_minimum: bool = False
    maximum: float | None = None
    unit: str | None = None
    optional: bool = False
    """May be left empty."""


class Category(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    title: str
    description: str
    keys: tuple[str, ...]


CATEGORIES: tuple[Category, ...] = (
    Category(
        id="display",
        title="Branding and display",
        description="What people see: names, formats and how often pages refresh.",
        keys=(
            "UI_APP_TITLE",
            "UI_APP_TAGLINE",
            "UI_DEFAULT_LOCALE",
            "UI_CURRENCY",
            "UI_PAGE_SIZE",
            "UI_POLL_INTERVAL_MS",
            "UI_PROGRESS_POLL_MS",
            "UI_TABLE_VIRTUALIZE_AFTER",
            "UI_CHART_RENDERER",
        ),
    ),
    Category(
        id="answers",
        title="Answers",
        description="Limits and formatting of answers, charts and the SQL fallback (L2).",
        keys=(
            "QUERY_MAX_ROWS",
            "QUERY_MAX_ROWS_SCANNED",
            "QUERY_MAX_QUESTION_CHARS",
            "QUERY_TIMEZONE",
            "QUERY_NUMBER_GROUPING",
            "QUERY_CURRENCY_SYMBOL",
            "QUERY_SUMMARY_TOP_N",
            "QUERY_CHART_MAX_BARS",
            "QUERY_CHART_MAX_SERIES",
            "QUERY_CHART_LABEL_CHARS",
            "QUERY_COMPOSE_PREVIEW_ROWS",
            "QUERY_REPAIR_MAX",
            "QUERY_COMPOSE_REPAIR_MAX",
            "QUERY_L2_ENABLED",
            "QUERY_L2_SCHEMA_MAX_TABLES",
            "QUERY_L2_SCHEMA_MAX_COLUMNS",
            "QUERY_L2_TIMEOUT_S",
            "CACHE_TTL_S",
        ),
    ),
    Category(
        id="retrieval",
        title="Retrieval",
        description="How much of the catalog each question sees.",
        keys=(
            "RETRIEVAL_TOP_DOMAINS",
            "RETRIEVAL_TOP_K",
            "RETRIEVAL_MAX_ENTITIES",
            "RETRIEVAL_VALUE_TOP_K",
            "RETRIEVAL_TOKEN_BUDGET",
            "RETRIEVAL_BUDGET_DOMAINS",
            "RETRIEVAL_BUDGET_ENTITIES",
            "RETRIEVAL_BUDGET_MEMBERS",
            "RETRIEVAL_BUDGET_VALUES",
            "RETRIEVAL_BUDGET_JOINS",
            "RETRIEVAL_CHARS_PER_TOKEN",
        ),
    ),
    Category(
        id="models",
        title="Language models",
        description="Timeouts, retries and token limits per stage. Which models and servers "
        "is set in .env.",
        keys=(
            "LLM_TIMEOUT_S",
            "LLM_MAX_RETRIES",
            "LLM_FRONTIER_REFUSAL_FALLBACK",
            "QUERY_ROUTER_MAX_TOKENS",
            "QUERY_IR_MAX_TOKENS",
            "QUERY_DELTA_MAX_TOKENS",
            "QUERY_COMPOSE_MAX_TOKENS",
            "QUERY_L2_MAX_TOKENS",
        ),
    ),
    Category(
        id="ingestion",
        title="Ingestion and catalog",
        description="Profiling, relationship discovery, enrichment and the ingest schedule.",
        keys=(
            "INGEST_SCHEDULE_CRON",
            "INGEST_CONNECT_TIMEOUT_S",
            "INGEST_PROFILE_TOP_K",
            "INGEST_SAMPLE_ROWS",
            "INGEST_STATUS_MAX_DISTINCT",
            "INGEST_VALUE_MAX_DISTINCT",
            "INGEST_EXCLUDE_TABLES",
            "INGEST_GROUP_MIN_CONFIDENCE",
            "INGEST_OVERLAP_SAMPLE_ROWS",
            "INGEST_OVERLAP_MIN_RATIO",
            "INGEST_RELATIONSHIP_MIN_CONFIDENCE",
            "INGEST_QUERY_LOG_LOOKBACK_DAYS",
            "INGEST_QUERY_LOG_LIMIT",
            "INGEST_ENRICH_BATCH_COLUMNS",
            "INGEST_ENRICH_SAMPLE_VALUES",
            "INGEST_ENRICH_MAX_TOKENS",
        ),
    ),
    Category(
        id="review",
        title="Review and confidence",
        description="When generated artifacts are accepted, reviewed or hidden.",
        keys=(
            "INGEST_CONF_HIGH",
            "INGEST_CONF_LOW",
            "INGEST_IMPACT_CUT",
            "INGEST_SPOTCHECK_RATE",
            "INGEST_TARGET_PRECISION",
            "INGEST_HIDE_PRECISION",
            "INGEST_RECALIBRATION_MIN_SAMPLES",
            "INGEST_RECALIBRATION_CRON",
        ),
    ),
    Category(
        id="drafting",
        title="Metric drafting",
        description="Drafting metrics from the sources' query logs.",
        keys=(
            "SEMANTIC_DRAFT_SCHEDULE_CRON",
            "SEMANTIC_DRAFT_LOOKBACK_DAYS",
            "SEMANTIC_DRAFT_LOG_LIMIT",
            "SEMANTIC_DRAFT_MIN_STATEMENTS",
            "SEMANTIC_DRAFT_MAX_NEW",
            "SEMANTIC_DRAFT_BATCH",
            "SEMANTIC_DRAFT_MAX_TOKENS",
        ),
    ),
    Category(
        id="insights",
        title="Insights",
        description="The insight sweep, its ranking and narration, and the evidence checks.",
        keys=(
            "INSIGHTS_SCHEDULE_CRON",
            "INSIGHTS_RANK_HALF_LIFE_H",
            "INSIGHTS_DIGEST_MAX_ITEMS",
            "INSIGHTS_NARRATE_MAX_TOKENS",
            "INSIGHTS_NARRATE_CACHE_TTL_S",
            "INSIGHTS_NARRATE_REPAIR_MAX",
            "INSIGHTS_EVIDENCE_TOLERANCE",
            "LAYA_MIN_SAMPLE",
            "LAYA_MAX_FRESHNESS_H",
            "LAYA_MIN_CONFIDENCE",
        ),
    ),
    Category(
        id="forecasts",
        title="Forecasts",
        description="Models, horizons, backtesting and the forecast schedule.",
        keys=(
            "FORECAST_SCHEDULE_CRON",
            "FORECAST_HORIZON_DAYS",
            "FORECAST_MODELS",
            "FORECAST_INTERVALS",
            "FORECAST_MAX_SERIES",
            "FORECAST_SIMULATIONS",
            "FORECAST_BACKTEST_FOLDS",
            "FORECAST_BACKTEST_MIN_TRAIN",
            "FORECAST_PUBLISH_MARGIN",
            "FORECAST_COHERENCE_TOLERANCE",
            "FORECAST_RECONCILE_METHOD",
            "FORECAST_ARIMA_MAX_ORDER",
            "FORECAST_GBM_ROUNDS",
            "FORECAST_GBM_DEPTH",
            "FORECAST_GBM_LEARNING_RATE",
            "FORECAST_SCENARIO_MAX_ADJUSTMENTS",
            "FORECAST_EXPLAIN_MAX_TOKENS",
            "FORECAST_EXPLAIN_REPAIR_MAX",
            "FORECAST_EXPLAIN_CACHE_TTL_S",
        ),
    ),
    Category(
        id="agents",
        title="Agents",
        description="Each agent's steps, token and time budgets, and how tasks are run.",
        keys=(
            "AGENT_L3_ENABLED",
            "AGENT_ANALYST_MAX_STEPS",
            "AGENT_ANALYST_MAX_INPUT_TOKENS",
            "AGENT_ANALYST_MAX_OUTPUT_TOKENS",
            "AGENT_ANALYST_TURN_MAX_TOKENS",
            "AGENT_ANALYST_TOOL_UNITS",
            "AGENT_ANALYST_DEADLINE_S",
            "AGENT_ADVISOR_MAX_STEPS",
            "AGENT_ADVISOR_MAX_INPUT_TOKENS",
            "AGENT_ADVISOR_MAX_OUTPUT_TOKENS",
            "AGENT_ADVISOR_TURN_MAX_TOKENS",
            "AGENT_ADVISOR_TOOL_UNITS",
            "AGENT_ADVISOR_DEADLINE_S",
            "AGENT_STEWARD_MAX_STEPS",
            "AGENT_STEWARD_MAX_INPUT_TOKENS",
            "AGENT_STEWARD_MAX_OUTPUT_TOKENS",
            "AGENT_STEWARD_TURN_MAX_TOKENS",
            "AGENT_STEWARD_TOOL_UNITS",
            "AGENT_STEWARD_DEADLINE_S",
            "AGENT_STEWARD_MAX_PROPOSALS",
            "AGENT_BREAKER_FAILURES",
            "AGENT_REPEAT_LIMIT",
            "AGENT_OBSERVATION_CHARS",
            "AGENT_FINAL_RESERVE_TOKENS",
            "AGENT_DEADLINE_MARGIN_S",
            "AGENT_DELEGATE_WAIT_S",
            "AGENT_POLL_INTERVAL_S",
            "ORCH_MAX_CONCURRENT",
            "ORCH_TOOL_UNITS",
            "ORCH_BOARD_SIZE",
            "ORCH_WORKER_POLL_MS",
            "ORCH_WORKER_MAX_ATTEMPTS",
            "ORCH_OVERDUE_GRACE_S",
        ),
    ),
    Category(
        id="security",
        title="Sign-in and governance",
        description="Sessions, lockouts, tool tokens and approvals.",
        keys=(
            "AUTH_ACCESS_TTL_S",
            "AUTH_REFRESH_TTL_S",
            "AUTH_PASSWORD_MIN_LENGTH",
            "AUTH_MAX_FAILED_LOGINS",
            "AUTH_LOCKOUT_S",
            "AUTH_LOGIN_RATE_PER_MIN",
            "GOV_DEFAULT",
            "GOV_TOKEN_TTL_S",
            "GOV_TOKEN_MAX_TTL_S",
            "GOV_APPROVAL_TTL_S",
            "GOV_APPROVER_ROLES",
            "GOV_DELEGATION_MAX_DEPTH",
        ),
    ),
    Category(
        id="costs",
        title="Costs and telemetry",
        description="Spending budgets and alerts, trace sampling, and eval spend.",
        keys=(
            "COST_DAILY_BUDGET",
            "COST_USER_DAILY_BUDGET",
            "COST_ALERT_THRESHOLDS",
            "COST_RETENTION_DAYS",
            "TRACE_SAMPLE_RATE",
            "EVAL_MAX_COST",
            "EVAL_SAMPLE",
            "EVAL_AGENT_SAMPLE",
        ),
    ),
    Category(
        id="operations",
        title="Timeouts and workers",
        description="Time limits on components, and background worker capacity.",
        keys=(
            "INFRA_PROBE_TIMEOUT_S",
            "VECTOR_TIMEOUT_S",
            "CUBE_TIMEOUT_S",
            "CELERY_TASK_TIME_LIMIT_S",
            "CELERY_WORKER_CONCURRENCY",
            "META_DB_POOL_MAX",
        ),
    ),
)

TUNABLE: frozenset[str] = frozenset(k for c in CATEGORIES for k in c.keys)

_UNITS = (
    ("_ms", "ms"),
    ("_s", "seconds"),
    ("_h", "hours"),
    ("_days", "days"),
    ("_kib", "KiB"),
)
_WORDS = {"l2": "L2", "l3": "L3", "ttl": "TTL", "ir": "IR", "gbm": "GBM", "arima": "ARIMA"}


def label_of(field: KeyField) -> str:
    """``l2_timeout_s`` -> ``L2 timeout``; the unit is shown separately."""
    name = field.name
    if name.endswith("cron"):
        base = name.removesuffix("cron").removesuffix("_")
        name = base if base.endswith("schedule") else f"{base}_schedule".lstrip("_")
    for suffix, _ in _UNITS:
        if name.endswith(suffix):
            name = name.removesuffix(suffix)
            break
    words = [_WORDS.get(w, w) for w in name.split("_")]
    text = " ".join(words)
    return text[:1].upper() + text[1:]


def unit_of(field: KeyField) -> str | None:
    return next((unit for suffix, unit in _UNITS if field.name.endswith(suffix)), None)


def spec_of(key: str) -> SettingSpec:
    field = KEY_FIELDS[key]
    annotation = field.field.annotation
    optional = False
    args = typing.get_args(annotation)
    if typing.get_origin(annotation) in (typing.Union, types.UnionType) and type(None) in args:
        optional = True
        annotation = next(a for a in args if a is not type(None))
    kind: SettingKind
    options: tuple[str, ...] = ()
    if annotation is bool:
        kind = "boolean"
    elif typing.get_origin(annotation) is Literal:
        kind, options = "choice", tuple(str(a) for a in typing.get_args(annotation))
    elif annotation is int:
        kind = "integer"
    elif annotation in (float, Decimal):
        kind = "number"
    elif typing.get_origin(annotation) in (tuple, frozenset, list):
        kind = "list"
    elif field.name.endswith("cron"):
        kind = "schedule"
    else:
        kind = "text"
    minimum = maximum = None
    exclusive = False
    for rule in field.field.metadata:
        if isinstance(rule, annotated_types.Gt):
            minimum, exclusive = float(rule.gt), True  # type: ignore[arg-type]
        elif isinstance(rule, annotated_types.Ge):
            minimum = float(rule.ge)  # type: ignore[arg-type]
        elif isinstance(rule, annotated_types.Lt | annotated_types.Le):
            maximum = float(getattr(rule, "lt", getattr(rule, "le", 0)))
    return SettingSpec(
        key=key,
        label=label_of(field),
        description=_clean(field.field.description or ""),
        kind=kind,
        options=options,
        minimum=minimum,
        exclusive_minimum=exclusive,
        maximum=maximum,
        unit=unit_of(field),
        optional=optional,
    )


def _clean(text: str) -> str:
    """Docstring prose on one line, RST literals unquoted."""
    return re.sub(r"\s+", " ", text.replace("``", "`")).strip()


def specs(keys: Sequence[str] | None = None) -> list[SettingSpec]:
    return [spec_of(k) for k in (keys if keys is not None else sorted(TUNABLE))]
