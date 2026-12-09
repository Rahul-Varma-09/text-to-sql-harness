# harness.core

Port Protocols and the shared models every other module speaks. Everything is re-exported
from `harness.core`; import from there, never from submodules.

**Delivered in:** P0.3 (models, ports), P0.4 (in-memory fakes and contract suites)

## Shared models

All are frozen pydantic models that reject unknown fields and round-trip through JSON.

| Model | Used by | Notes |
| --- | --- | --- |
| `Principal` | everything | `roles`, `domains` (non-empty exactly for Domain Heads), `db_role`, `on_behalf_of` (agents only) |
| `QueryIR` | query, insights, forecast | Engine-neutral: semantic members (`orders.revenue`), filters with checked arity, `TimeWindow` with absolute or relative `period`, `order_by` over selected members. `QueryIR.model_json_schema()` is the structured-output schema. Member existence is checked later by `validate_ir` (P3.1). |
| `Finding`, `Evidence`, `Measure`, `Impact`, `Verdict`, `Validation` | insights | Evidence carries the IR, a result hash and a `Measure` (how `observed` comes from the IR's rows) for independent re-validation (P7.6), whose result is the finding's `Validation`; `Verdict` is Laya's decision with rule ids. |
| `EventDraft`, `Event` | memory | Dotted `type`, JSON `payload`, gap-free `seq` per stream assigned by the store. |
| `TaskEnvelope`, `Budget` | orchestration, governance | Principal, scopes, budget; `delegation_depth` is 0 exactly for root tasks. `Budget.fits_within` checks narrowing. |

## Text a model reads as data (P10.6)

`harness.core.untrusted` is the one screen for database values on their way into a model
prompt (the answer composer's fact sheet, ingestion enrichment's examples and comments, the
agents' tool results, insight narration, the L2 schema notes). `screen_text(value)` /
`screen(nested)`:

- drops invisible characters (zero-width, bidi overrides, control and format characters;
  newlines and tabs kept);
- replaces a value that reads as instructions (`injection_signs`, the input guard's own
  `INJECTION_PATTERNS`) with `WITHHELD`;
- masks personal data by shape (`mask_pii`, `PII_PATTERNS`): email, phone (Indian and
  `+` international), PAN, Aadhaar, card numbers (Luhn-checked) become `<email>`, `<phone>`...

- hides personal columns (P10.6, S4): `personal_column(name)` knows them by name (e-mail,
  phone, address, date of birth, PAN, Aadhaar, passport, OTP, account and card numbers;
  person names stay readable); `screen` turns a mapping's value under such a key, and every
  cell of such a column in a `columns` + `rows` table, into `PERSONAL`; the composer and
  enrichment check column names the same way.

Clean values come back byte for byte, so prompts over ordinary data (and their recorded
replays) are unchanged. Only what a model reads is screened; people see the real values.
The gateway also masks personal data in audit notes (`mask_pii`), since an error message
can repeat a call's arguments.

## Ports

All are `runtime_checkable` Protocols, listed in `harness.core.PORTS`. I/O ports are async.

| Port | Adapter task | Methods |
| --- | --- | --- |
| `Clock` | fake in P0.4 | `now()` |
| `LlmClient` | P0.5 `adapter_llm` | `complete(LlmRequest) -> LlmResponse`; requests carry `purpose`, `tier`, optional `response_schema` and `effort`, no sampling parameters |
| `SourceAdapter` | P1.3 ClickHouse, P1.4 Postgres, P5 others | `test_connection`, `introspect` (incl. declared `foreign_keys`), `profile`, `read_query_log`, `value_overlap` (P1.7), `explain`, `execute` (under the principal's `db_role`, row-capped) |
| `UsageSink` | P0.6 (cost, OTLP) | `record(UsageRecord)`: one record per LLM call, with `source` live/replay/fake |
| `VectorStore` | P2.8 Qdrant | `upsert`, `delete`, `search` (the adapter embeds text) |
| `CacheStore` | P3.10 Redis (`adapter_cache_redis`), in memory | `get`, `set` with a TTL, `delete`, `delete_prefix`; behind the semantic and result caches |
| `StoreBundle.events` | P3.9 Postgres (`events` table), in memory | the `EventStore` behind conversation memory |
| `QueryCompiler` | P3.5 Cube | `compile(plan, principal)` (the source's SQL, `native` engine query), `execute(plan, principal)` (under `db_role`, `plan.limit` rows, `truncated`), `warm(db_roles)`; plans are `QueryPlan` (IR plus resolved dates, limits, member types, source) |
| `CatalogStore` | P1.1 `adapter_store_postgres` | sources, ingest runs, objects and columns (with object hashes for incremental runs), latest column profiles, and artifacts keyed by (source, kind, subject) whose content changes create versions with evidence; identical content is not a new version |
| `UserStore` | P1.1 `adapter_store_postgres` | users, refresh sessions, app-role to database-role mappings |
| `AuditLog` | P2.7 `adapter_store_postgres` (`audit_log`, append-only) | `record` (append; duplicate ids refused), `entries(subject=, action_prefix=, limit=)` newest first, ties in recording order; `latest(subjects, action_prefix=)` the newest entry per subject in one read (Postgres: `DISTINCT ON` over the `(subject, at, seq)` index) |
| `SemanticStore` | P2.5 `harness.semantic.YamlSemanticStore` | `load`, `put_entity`, `delete_entity`, `put_vocabulary` |
| `StoreBundle` | `memory` (built in), `postgres` | `users` + `catalog`, `open()` / `close()`; chosen by `META_DB_ADAPTER` through the `t2s.stores` entry points |
| `EventStore` | P3.9 Postgres | `append` with optimistic concurrency (`expected_last_seq`, `NEW_STREAM`), `read` by seq range |
| `DigestSender`, `TicketSink` | P7.9 `app/delivery.py` outbox (JSON files), in memory | `send(OutgoingDigest) -> Receipt`, `create(TicketDraft) -> TicketRef`; the same `reference` again delivers once. Reached only by approved tools. |

`SystemClock` is the production `Clock`.

## In-memory fakes

Exported from `harness.core`; deterministic, no I/O. Configuration can select them
(`VECTOR_ADAPTER=memory`, `SOURCE__<ID>__ADAPTER=memory`).

| Fake | Port | Notes |
| --- | --- | --- |
| `FakeClock(start, tick)` | `Clock` | `advance(delta)`; never goes backwards |
| `InMemoryEventStore` | `EventStore` | lock-protected optimistic concurrency |
| `FakeLlmClient(responses)` | `LlmClient` | answers by `request.purpose`; unscripted purpose raises; records `calls`; word-count tokens; applies `stop` and `max_tokens` |
| `InMemoryUsageSink` | `UsageSink` | keeps `records` |
| `InMemoryDigestSender(clock)`, `InMemoryTicketSink(clock)` | `DigestSender`, `TicketSink` | keep `sent` / `created`; once per reference |
| `InMemoryVectorStore` | `VectorStore` | word-overlap cosine instead of embeddings |
| `FakeQueryCompiler([rows])` | `QueryCompiler` | `-- fake` statement naming the members; scripted rows by member ref, cut to the plan's limit; records `compiled`, `executed`, `warmed` |
| `InMemorySourceAdapter(id, [FakeTable], clock=...)` | `SourceAdapter` | `FakeTable.namespace` (an attached SQLite database each, so `silver.sz_trip` resolves) and `foreign_keys`; stdlib SQLite in memory, read-only after seeding; real SQL runs; records `executed_roles`; timeouts via progress handler |

Each passes its port's contract suite in `testkit.contracts` (T2, `tests/contract/core`).

Ports added by the tasks that first need them: `QueryCompiler` (P3.5), `Orchestrator`
(P6.7), `ForecastModel` (P8.2).

Errors crossing ports: `HarnessError`, `ConcurrencyConflictError`, `SourceUnavailableError`,
`QueryLimitExceededError`, `AccessDeniedError`, `QueryFailedError`, `LlmUnavailableError`, `LlmRequestError`, `ReplayMissError`. Adapters translate driver errors into these.
