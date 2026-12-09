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

## Log masking (P10.6, S2)

`install_log_masking()` wraps the process's log record factory: every record's message
template and each of its arguments, its traceback and stack text pass through
`harness.core.mask_pii` as the record is created, so no handler (console, file, OTLP) ever
sees personal data. The arguments keep their shape (a tuple stays a tuple of the same length):
uvicorn's access formatter unpacks its five by position, and collapsing them broke every
access line once. `create_app` and the Celery worker install it; installing twice wraps once.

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

## The cost ledger and budget alerts (P10.5)

`CostLedger` (`Container.costs`) is the recorder's forward: every costed call is

- **kept** as a `cost.recorded` event on the day's stream (`costs:<YYYY-MM-DD>`, UTC) with
  who and what it was spent for: `UsageScope` (`harness.core`: `set_usage_scope`,
  `usage_scope`, a context variable). The ask pipeline sets the user (the one an agent acts
  for) and the lane (`routing` until the router decides, then `L0`..`L3`), and puts the
  scope back after the question; the in-process orchestrator sets the task's user and kind
  (`agent.analyst`...). Work no person asked for is `system` on `background`;
- **summed** into shared billed totals in the cache store (`incr` in millionths): the day's
  and each user's;
- **watched**: reaching a share of `COST_DAILY_BUDGET` or `COST_USER_DAILY_BUDGET`
  (`COST_ALERT_THRESHOLDS`, e.g. `0.5,0.8,1.0`) raises one `observability.cost.alert`
  audit entry and a warning, once a day per budget and share, across processes. A budget
  of 0 is none; alerts never stop a call. Counters and marks live `COST_RETENTION_DAYS`.

`report(start, end)` is the cost dashboard's data (P10.8): rows by day, lane, model and user
(calls, tokens, billed and list cost, unpriced calls), totals, and today's budgets. Admins
read it at `GET <prefix>ROUTE_ADMIN/costs?from=&to=` (default the last 7 days, at most 92).
Writes run as background tasks (`flush()` waits); a failing store is logged, never raised.

## The load test (P10.5)

`make load` (`app/load.py`, T4 before every release) runs `tests/load/profile.yaml`
against a running API (`BASE_URL=` for another): `users` at once, each asking
`requests_per_user` of the profile's golden questions through the ask endpoint, timed to
each stream's `done`. It authenticates as its own `load-<run id>` principal with a token
signed in memory from the settings' key (run it where you hold that key), reads the run's
spend from the cost report, and checks p50/p95 latency, error rate, answered rate,
throughput and cost per answer against the profile's thresholds. The JSON report goes to
`.cache/load/`; the exit code is 1 on any failed threshold.

The canary check (`make canary`, `app/canary.py`, P10.7) runs the lighter
`tests/load/canary.yaml` with the same runner against the serving build and the new one at
once and compares them; see `docs/runbook/release.md`.
