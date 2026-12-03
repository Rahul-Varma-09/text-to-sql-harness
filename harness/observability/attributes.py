"""Standard span attribute keys. Every stage span carries STAGE and MODULE; the rest are set
when known. LLM keys follow the OpenTelemetry GenAI semantic conventions where they exist."""

from typing import Final


class SpanAttr:
    """Attribute keys, e.g. ``SpanAttr.STAGE``."""

    STAGE: Final = "t2s.stage"
    MODULE: Final = "t2s.module"
    PRINCIPAL_ID: Final = "t2s.principal_id"
    PRINCIPAL_KIND: Final = "t2s.principal_kind"
    SESSION_ID: Final = "t2s.session_id"
    TASK_ID: Final = "t2s.task_id"
    LANE: Final = "t2s.lane"
    SOURCE_ID: Final = "t2s.source_id"

    GEN_AI_SYSTEM: Final = "gen_ai.system"
    GEN_AI_REQUEST_MODEL: Final = "gen_ai.request.model"
    GEN_AI_RESPONSE_MODEL: Final = "gen_ai.response.model"
    GEN_AI_INPUT_TOKENS: Final = "gen_ai.usage.input_tokens"
    GEN_AI_OUTPUT_TOKENS: Final = "gen_ai.usage.output_tokens"
    LLM_PURPOSE: Final = "t2s.llm.purpose"
    LLM_TIER: Final = "t2s.llm.tier"
    LLM_SOURCE: Final = "t2s.llm.source"
    LLM_CACHE_READ_TOKENS: Final = "t2s.llm.cache_read_tokens"
    LLM_CACHE_WRITE_TOKENS: Final = "t2s.llm.cache_write_tokens"
    LLM_STOP_REASON: Final = "t2s.llm.stop_reason"
    LLM_LATENCY_MS: Final = "t2s.llm.latency_ms"
    LLM_COST: Final = "t2s.llm.cost"
    LLM_COST_CURRENCY: Final = "t2s.llm.cost_currency"
    LLM_BILLABLE: Final = "t2s.llm.billable"
