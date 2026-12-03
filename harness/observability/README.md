# harness.observability

Tracing, usage and cost recording.

**Delivered in:** P0.6 (P10.5 adds load/cost tests, budget alerts and dashboard data)

## Public interface

```python
from harness.observability import Tracer, configure_tracing, load_prices, UsageCostRecorder

telemetry = configure_tracing(settings.observability, settings.app, set_global=True)  # once
tracer = Tracer("query")  # one per module

with tracer.stage("router", principal=principal, session_id=sid, lane="L1"):
    ...
```

| Name | Purpose |
| --- | --- |
| `configure_tracing(observability, app, *, extra_processors=(), set_global=False)` | Builds the `TracerProvider`: `service.name` and `deployment.environment` resource, `ParentBased(TraceIdRatioBased(TRACE_SAMPLE_RATE))` sampling, and an OTLP/HTTP exporter **only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set** (headers from `OTEL_EXPORTER_OTLP_HEADERS`). Returns `Telemetry(provider, exporter_enabled)`. |
| `Tracer(module, provider=None)` | `stage(name, ...)` opens one span named `<module>.<stage>`; `traced(name)` decorates async functions. Exceptions are recorded, mark the span as an error, and propagate. |
| `SpanAttr` | The standard attribute keys (below). |
| `load_prices(path)` → `PriceTable` | Token prices from the TOML file at `LLM_PRICES_FILE` (`config/llm_prices.toml`). |
| `UsageCostRecorder(prices, forward=())` | The production `UsageSink`: costs each call, annotates the current span, keeps `totals()` per (purpose, model, source), forwards `CostedUsage` to consumers. |

## Standard span attributes

Every stage span: `t2s.stage`, `t2s.module`. When known: `t2s.principal_id`,
`t2s.principal_kind`, `t2s.session_id`, `t2s.task_id`, `t2s.lane`, `t2s.source_id`. Extra
attributes must be namespaced (contain a dot).

LLM calls (one `llm.complete` span each, from `adapter_llm.MeteredLlmClient` when given a
tracer): `t2s.llm.purpose`, `t2s.llm.tier`, `t2s.llm.source`, `gen_ai.system`,
`gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`,
`gen_ai.usage.output_tokens`, `t2s.llm.cache_read_tokens`, `t2s.llm.cache_write_tokens`,
`t2s.llm.stop_reason`, `t2s.llm.latency_ms`, `t2s.llm.cost`, `t2s.llm.cost_currency`,
`t2s.llm.billable`.

## Costs

Cost is list price from the table, quantized to 1e-6. Only `live` calls are billable;
replayed and fake calls carry their list-price cost but `billable=false`, so evals can compare
token cost without spending. A model missing from the table gets `cost=None` and one warning;
`tests/unit/observability/test_costs.py` fails if a model named in the env files has no price.
Prices are list prices as of the date in the TOML header; keep them current there.
