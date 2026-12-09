# Text-to-SQL Harness — Development Plan

Nov 30, 2026 · @Rahul Varma

## Ground rules

The plan runs in **11 phases (P0–P10)**. Each phase ends in a working, demoable slice: backend, React UI and tests together. Every phase has an exit gate. Five rules apply to every task.

1. **Modules talk only through ports.** Each module (`knowledge`, `semantic`, `query`, `memory`, `insights`, `forecast`, `governance`, `orchestration`, `skills`, `evals`) exposes a Python package with a public interface and its own tests. A module may import another module's interface, never its internals. Adapters live in separate packages and are selected by configuration.
2. **Nothing is hardcoded.** API base paths, route prefixes, hosts, ports, DSNs, model IDs, thresholds, budgets, feature flags, UI routes and polling intervals all come from `.env`. Code reads one typed `Settings` object, never `os.environ` directly. A CI check fails the build on string literals that look like URLs, ports, DSNs or model IDs outside the settings module (Section 3).
3. **Every task ships with its tests.** Unit tests come with the task. Contract tests come with every new adapter. Phase exit tests come with every phase. The default suite must stay fast (Section 4).
4. **Fakes before infrastructure.** Every port gets an in-memory fake in P0. Tasks are developed and tested against fakes first; real engines are exercised only in the integration tier.
5. **UI grows with the backend.** Each phase adds the screens its backend makes possible, built from the shared component library and driven by runtime configuration (Section 16).

**Definition of done for a task:**

- [ ] Code behind its port, with no new hardcoded values
- [ ] New settings added to `.env.example` with a comment and a safe default
- [ ] Unit tests, plus contract tests if it is an adapter
- [ ] Traced: one span per stage with the standard attributes
- [ ] Fast suite green within its time budget
- [ ] README section in the module updated

Task IDs use the form `P<phase>.<n>`. Sizes are S (≤ 2 days), M (3–5 days) and L (1–2 weeks) for one engineer; they are planning estimates, not commitments.

## Phases at a glance

The order follows dependencies: data foundation first, then the main question-answering path, then breadth, governance, insights and agents. Agents come after governance, so nothing ever runs ungoverned.

&#91;embedded content: development roadmap · 11 phases with exit gates\]

P3 is highlighted because its gate is the first measured comparison with today's system. Every later phase is judged against that baseline.

## Single-developer sequencing

With one developer, the phases are delivered as four releases, each usable on its own. By the task sizes in this plan, the whole programme is roughly **19 months** for one person, and the first release is roughly **8–9 months**. These are planning estimates (S = 1.5, M = 4, L = 7.5 working days on average); treat them as a scale, not a schedule.

| Release | What users get | Phases and tasks | Estimate |
| --- | --- | --- | --- |
| R1 Ask ClickHouse | Chat answers on certified ClickHouse metrics, with review and catalog screens | P0, P1 (without P1.4), P2, P3, P4 | About 180 days |
| R2 Mistakes and growth findings | Insights inbox, Laya verdicts, approved digests | P6 (without P6.6 and P6.8), P7 | About 78 days |
| R3 More engines and forecasts | Postgres, MongoDB, Cassandra rerouting, Trino joins, forecasts | P1.4, P5, P8 | About 69 days |
| R4 Agents and production | L3 analysis, Growth Advisor, MCP, Hermes in dev, Scion decision, hardening | P6.6, P6.8, P9, P10 | About 77 days |

The governance gateway still lands before any agent: R2 builds it for approvals and delivery, and R4 adds the agent-facing parts.

To shorten R1 without hurting the design, these can be deferred to R2: metric drafting from logs (P2.6), threshold recalibration (P2.4), and the semantic editor UI (P2.11, editing the store's files directly until then). Together they save about 20 days. A second developer on the UI from P0.10 onward would take P4 off the critical path and save about 3 weeks in R1.

## Configuration: everything starts in .env

The backend reads one typed `Settings` object built from `.env`. The React app is built once and reads its configuration at runtime from a file generated from `.env`, so the same build runs in every environment. A new setting is always added to `.env.example` first, then to `Settings`, then used.

### Files

| File | Committed | Purpose |
| --- | --- | --- |
| `.env.example` | Yes | Every key, with a comment and a safe default; the single reference |
| `.env` | No | Local values |
| `.env.test` | Yes | Fast-suite values: fakes, replay LLM, no network |
| `.env.integration` | Yes | Container hosts for the integration tier |
| `web/.env` | No | Only the runtime-config URL and the dev-proxy target |

`ENV_FILE` selects the file to load. In production the same keys are injected as environment variables from the secret manager; no code changes between environments.

### .env.example (abridged)

```bash
# --- App ---
APP_ENV=dev                         # dev | staging | prod
APP_NAME=t2s-harness
LOG_LEVEL=INFO

# --- API surface (no path is hardcoded) ---
API_HOST=0.0.0.0
API_PORT=8080
API_BASE_PATH=/api
API_VERSION=v1
API_CORS_ORIGINS=http://localhost:5173
ROUTE_CONFIG=/config
ROUTE_AUTH=/auth
ROUTE_ASK=/ask
ROUTE_SESSIONS=/sessions
ROUTE_SOURCES=/sources
ROUTE_REVIEW=/review
ROUTE_SEMANTIC=/semantic
ROUTE_INSIGHTS=/insights
ROUTE_FORECASTS=/forecasts
ROUTE_APPROVALS=/approvals
ROUTE_ADMIN=/admin
ROUTE_EVALS=/evals
ROUTE_HEALTH=/health
ROUTE_MCP=/mcp

# --- Auth (in-house, through the API) ---
AUTH_PROVIDER=internal
AUTH_JWT_SIGNING_KEY=
AUTH_JWT_ALGORITHM=HS256
AUTH_ACCESS_TTL_S=900
AUTH_REFRESH_TTL_S=604800
AUTH_PASSWORD_HASH=argon2id
AUTH_PASSWORD_MIN_LENGTH=12
AUTH_MAX_FAILED_LOGINS=5
AUTH_LOCKOUT_S=900
AUTH_LOGIN_RATE_PER_MIN=10
AUTH_BOOTSTRAP_ADMIN_EMAIL=          # first admin, created once at startup

# --- Stores ---
META_DB_DSN=
MEMORY_DB_DSN=
MEMORY_CACHE_URL=                    # optional Redis
VECTOR_ADAPTER=qdrant
VECTOR_URL=
VECTOR_COLLECTION_PREFIX=t2s_
VECTOR_HYBRID=true

# --- Jobs (Celery + Beat) ---
CELERY_BROKER_URL=
CELERY_RESULT_BACKEND=
CELERY_DEFAULT_QUEUE=t2s-default
CELERY_QUEUES=ingest,insights,forecast,agents
CELERY_TASK_TIME_LIMIT_S=1800
CELERY_WORKER_CONCURRENCY=4

# --- LLM ---
LLM_MODE=live                        # live | replay | fake
LLM_SMALL_ADAPTER=anthropic
LLM_SMALL_MODEL=                     # approved Claude Haiku model ID
LLM_FRONTIER_ADAPTER=anthropic
LLM_FRONTIER_MODEL=                  # approved Claude Sonnet model ID
LLM_API_KEY=
LLM_TIMEOUT_S=60
LLM_REPLAY_DIR=tests/cassettes

# --- Semantic engine (Cube Core) ---
SEMANTIC_ENGINE=cube                 # cube | native
CUBE_API_URL=
CUBE_API_SECRET=
CUBE_MODEL_DIR=semantic/cube_model   # generated from the semantic store; never hand-edited
CUBE_TIMEOUT_S=30

# --- Sources (one block per id in SOURCE_IDS) ---
SOURCE_IDS=sales_ch,core_pg,catalog_mongo,events_cass
SOURCE__SALES_CH__ADAPTER=clickhouse
SOURCE__SALES_CH__DSN=
SOURCE__SALES_CH__ROLE=harness_ro
SOURCE__EVENTS_CASS__ANALYTICS_ROUTE=sales_ch

# --- Query plane ---
RETRIEVAL_TOP_DOMAINS=2
RETRIEVAL_TOP_K=10
RETRIEVAL_TOKEN_BUDGET=6000
QUERY_MAX_ROWS=10000
QUERY_TIMEOUT_S=30
QUERY_MAX_ROWS_SCANNED=500000000
QUERY_REPAIR_MAX=2
FEDERATION_ROW_CAP=200000            # DuckDB below, Trino above
TRINO_URL=
TRINO_CATALOGS=clickhouse,postgresql,mongodb
TRINO_USER=
CACHE_TTL_S=3600

# --- Ingestion and trust ---
INGEST_SAMPLE_ROWS=100000
INGEST_CONF_HIGH=0.9
INGEST_CONF_LOW=0.6
INGEST_IMPACT_CUT=50
INGEST_SPOTCHECK_RATE=0.05
INGEST_SCHEDULE_CRON=0 2 * * *

# --- Insights, Laya, forecasting ---
LAYA_RULES_DIR=laya/rules
LAYA_MIN_SAMPLE=30                   # default; Domain Heads override per domain in the UI
LAYA_MAX_FRESHNESS_H=24
INSIGHTS_SCHEDULE_CRON=30 3 * * *
FORECAST_HORIZON_DAYS=90
FORECAST_INTERVALS=80,95
FORECAST_BACKTEST_FOLDS=4
FORECAST_SCHEDULE_CRON=0 4 * * 1

# --- Orchestration and agents ---
ORCH_INTERACTIVE=in_process
ORCH_BACKGROUND=in_process           # in_process | hermes | scion
ORCH_DEV_ONLY=hermes
HERMES_URL=
SCION_HUB_URL=
SCION_TEMPLATE_DIR=orchestration/scion_templates
AGENT_ANALYST_MAX_STEPS=8
AGENT_ANALYST_MAX_INPUT_TOKENS=60000
AGENT_GROWTH_MAX_STEPS=6

# --- Governance ---
GOV_POLICY_FILE=governance/policies/tools.yaml
GOV_DEFAULT=deny
GOV_TOKEN_TTL_S=300
GOV_TOKEN_SIGNING_KEY=
GOV_DELEGATION_MAX_DEPTH=2
GOV_AUDIT_SINK=postgres

# --- Skills ---
SKILLS_DIR=skills
SKILLS_PINNED=query-ir-generation@1.0.0,insight-narration@1.0.0

# --- Observability ---
OTEL_SERVICE_NAME=t2s-harness
OTEL_EXPORTER_OTLP_ENDPOINT=
TRACE_SAMPLE_RATE=0.2

# --- UI (served to the React app at runtime) ---
UI_APP_TITLE=Ask your data
UI_FEATURES=chat,review,semantic,insights,forecasts,approvals,admin,evals
UI_THEME=default
UI_DEFAULT_LOCALE=en-IN
UI_CURRENCY=INR
UI_STREAM_TRANSPORT=sse
UI_POLL_INTERVAL_MS=15000
UI_PAGE_SIZE=25
UI_CHART_RENDERER=chartjs            # chartjs | uplot
UI_TABLE_VIRTUALIZE_AFTER=200
```

The full file lists one `SOURCE__<ID>__*` block per source and one `AGENT_<NAME>_*` block per agent.

### Backend loading

```python
# harness/config/settings.py  — the only module that reads the environment
class ApiSettings(BaseModel):
    host: str
    port: int
    base_path: str
    version: str
    cors_origins: list[str]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=os.getenv("ENV_FILE", ".env"), env_nested_delimiter="__", extra="forbid"
    )
    app_env: Literal["dev", "staging", "prod"]
    api: ApiSettings
    routes: RouteSettings  # ROUTE_* keys
    llm: LlmSettings
    sources: dict[str, SourceSettings]
    ui: UiSettings
    # ... one sub-model per section above


@lru_cache
def get_settings() -> Settings:
    return Settings()  # fails fast at startup on a missing or invalid key


# app/main.py
s = get_settings()
prefix = f"{s.api.base_path}/{s.api.version}"
app.include_router(ask.router, prefix=prefix + s.routes.ask)
app.include_router(config_api.router, prefix=prefix + s.routes.config)
```

### React app loading

- `web/.env` holds only `VITE_RUNTIME_CONFIG_URL` and, for the dev server, `VITE_DEV_PROXY_TARGET`.
- At container start, a small script writes `runtime-config.json` from the same `.env` keys: API base URL, every `ROUTE_*`, every `UI_*`, and the auth settings the browser needs. The backend's `ROUTE_CONFIG` endpoint serves the same data for environments without a static host.
- The app loads that file before rendering, puts it in a `ConfigProvider`, and builds every URL through one API client: `api.url("ask")` resolves `base + version + routes.ask`.

### Enforcement

- `scripts/check_hardcoded.py` (backend) and an ESLint rule (frontend) fail CI on URL, host, port, DSN, API-path and model-ID literals outside the config modules.
- A test asserts that every `Settings` field has a matching key in `.env.example`, and the reverse.

## Test strategy: lightweight by default

The suite that runs on every commit uses no network, no database, no containers and no live LLM, and finishes in under two minutes. Heavier tiers run only when their code changes, at merge, or nightly. Every task and phase still has tests; they are tagged so each tier picks up only its own.

| Tier | What it checks | Runs | Infrastructure | Time budget |
| --- | --- | --- | --- | --- |
| T0 Static | Lint, types, hardcode check, `.env.example` parity, `skills-ref validate` | Every commit | None | < 30 s |
| T1 Unit | Pure logic against in-memory fakes; UI components in jsdom | Every commit | None | < 60 s backend, < 30 s UI |
| T2 Contract | Every adapter against its port's shared contract suite, fake variant | Every commit | None | < 20 s |
| T3 Integration | Real engines with tiny seed data; contract suites rerun on real adapters | Merge to main, or when that module or adapter changes | Containers, reused per session | < 8 min, parallel per engine |
| T4 Phase exit | End-to-end API flows per phase with replayed LLM responses; 5–10 browser smoke journeys | Nightly and before release | Containers + built web app | < 15 min |
| T5 Evals | Golden question sets against live models, cost-capped | Nightly; a 30-question sample on skill or model change | Live LLM | Capped by `EVAL_MAX_COST` |

### What keeps it fast

- **Fakes for every port**, written in P0: an in-memory catalog, vector store, memory store, LLM and source adapter. T1 and T2 never leave the process.
- **LLM replay.** With `LLM_MODE=replay`, the LLM adapter returns recorded responses keyed by a hash of the prompt and settings. Recordings are refreshed deliberately with `make record`, never automatically, so tests are deterministic and free.
- **Snapshot tests for compilers.** Each IR fixture compiles to a stored expected query for every engine. A diff shows exactly what changed, with no database needed.
- **Tiny seed data.** One synthetic retail dataset of about 20 tables and 10,000 rows, loaded once per session into each container in T3.
- **Selective runs.** CI maps changed files to modules through the import graph and runs only the affected T1–T3 tests; locally, `pytest-testmon` does the same. Full runs happen at merge and nightly.
- **Parallelism and limits.** `pytest -n auto` with xdist; `pytest-timeout` fails any T1 test over 1 second, so slow tests can't creep in.
- **UI.** Vitest and Testing Library with MSW mocking the API from the same route config; Playwright only for the T4 smoke journeys.

### Markers and commands

```bash
make test          # T0 + T1 + T2 on changed modules (default, < 2 min)
make test-all      # T0–T2 on everything
make test-int      # T3, optionally ENGINE=clickhouse
make test-phase P=3  # T4 exit tests for one phase
make eval-smoke    # T5 sample
make record        # refresh LLM replay recordings (needs live keys)
```

Pytest markers: `unit`, `contract`, `integration`, `phase(n)`, `eval`, plus one marker per engine. Each task in the phase tables lists the tests it must add and their tier.

## Phase 0 — Foundations

P0 builds the skeleton everything else plugs into: settings, ports, fakes, tracing, CI tiers and the web shell. Nothing business-specific is built yet.

**Exit gate:** `make test` runs in under 2 minutes; the API and the web shell both boot purely from `.env`; the web shell shows the health and config endpoints' responses.

| ID | Task | Module | Size | Depends on | Tests (tier) |
| --- | --- | --- | --- | --- | --- |
| P0.1 | Monorepo scaffold with `uv` workspaces and lockfile: `harness/`, `adapters/`, `app/`, `web/`, `skills/`, `tests/`, Makefile, pre-commit | repo | S | — | Lint and type checks run (T0) |
| P0.2 | Settings module, `.env.example`, `.env.test`, parity test, hardcode checker, ESLint rule | config | M | P0.1 | Parity, missing-key failure, checker catches literals (T0, T1) |
| P0.3 | Ports (all Protocols) and shared models: QueryIR, Finding, Event, TaskEnvelope, Principal | core | M | P0.2 | Schema round-trip and validation (T1) |
| P0.4 | In-memory fakes for every port, plus a reusable contract suite per port | core | M | P0.3 | Contract suites pass on fakes (T2) |
| P0.5 | LLM adapter with `live`, `replay` and `fake` modes; recorder; usage capture | adapters/llm | M | P0.3 | Replay hit and miss, usage recorded (T1, T2) |
| P0.6 | Tracing wrapper, usage and cost recorder, OTLP exporter switched by env | observability | S | P0.2 | Span attributes present; exporter off in tests (T1) |
| P0.7 | FastAPI app factory: routers mounted from settings, health and config endpoints, auth dependency that turns a token into a Principal | app | M | P0.2 | Routes resolve from env; Principal from token (T1) |
| P0.8 | Seed retail dataset and compose file for Postgres, ClickHouse, Qdrant and the Celery broker | tests/infra | M | P0.1 | Seed loads under 30 s (T3) |
| P0.9 | CI pipeline: tiers, affected-module selection, time budgets, nightly jobs | ci | M | P0.1 | A slow T1 test fails the build (T0) |
| P0.10 | Web shell: Vite + React + TypeScript, runtime-config loader, ConfigProvider, API client from routes, layout, feature-flag routing, design tokens | web | M | P0.7 | Config load, URL building, flag-gated routes (Vitest) |
| P0.11 | In-house auth service at `ROUTE_AUTH`: users and roles tables, argon2 password hashing, login, refresh, logout, current user, lockout and rate limits, bootstrap admin, app-role to database-role mapping | auth | M | P0.7 | Hashing, token expiry and refresh, lockout, role mapping (T1) |
| P0.12 | UI: login page, silent token refresh, route guards by role, Users and roles admin page | web | M | P0.10, P0.11 | Login flow and guards with MSW (Vitest) |

## Phase 1 — Knowledge ingestion on ClickHouse and Postgres

P1 rebuilds Architecture 1's ingestion behind the `SourceAdapter` port, deterministic-first and incremental. Human approval is not wired in yet; every artifact is stored with its evidence for P2 to score.

**Exit gate:** the seed ClickHouse source is registered, ingested and browsable in the UI (Postgres follows in R3). A second run with no schema change makes zero LLM calls.

| ID | Task | Module | Size | Depends on | Tests (tier) |
| --- | --- | --- | --- | --- | --- |
| P1.1 | Metadata store schema and migrations: sources, objects, columns, profiles, artifacts, evidence, versions | knowledge | M | P0.3 | Migrations apply and roll back (T3) |
| P1.2 | Source registry service; `register_source` and `test_connection` endpoints | knowledge | S | P1.1, P0.7 | Validation and secrets never echoed (T1) |
| P1.3 | ClickHouse adapter: introspect, sketch-based profiling, sort and partition keys, query-log reader | adapters/src\_clickhouse | M | P0.4 | Contract suite (T2 fake, T3 real) |
| P1.4 | Postgres adapter: introspect, profiling, declared keys, `pg_stat_statements` reader (delivered in R3) | adapters/src\_postgres | M | P0.4 | Contract suite (T2, T3) |
| P1.5 | Schema-hash change detection and incremental runs | knowledge | S | P1.3 | Only changed objects re-run (T1) |
| P1.6 | Rules-based column grouping (audit, date and time, money, IDs, status) | knowledge | M | P1.1 | Table-driven cases (T1) |
| P1.7 | Relationship inference with evidence: declared keys, name similarity, value overlap, query-log joins | knowledge | L | P1.3 | Synthetic schemas with known joins (T1); seed data (T3) |
| P1.8 | Batched, hash-gated LLM enrichment for descriptions and leftover groups | knowledge | M | P0.5, P1.6 | Replayed responses; no call when hash unchanged (T1) |
| P1.9 | Celery workers and Beat schedule; ingestion job from `INGEST_SCHEDULE_CRON`; queues from `CELERY_QUEUES` | knowledge, jobs | S | P1.5 | Tasks run eagerly in tests (`task_always_eager`); schedule parsing (T1) |
| P1.10 | UI: Sources page (register, test, run, status) and Catalog browser (objects, columns, profiles, groups, relationships) | web | M | P0.12, P1.2 | Components with MSW (Vitest) |

## Phase 2 — Semantic layer, scoring and review queue

P2 replaces approval-at-every-step with evidence-based trust and builds the semantic layer that query generation will target.

**Exit gate:** on the seed data, the review queue holds only low-confidence or high-impact items. About 10 metrics are certified. Card search passes its recall test, and the Cube spike meets its adoption checklist.

| ID | Task | Module | Size | Depends on | Tests (tier) |
| --- | --- | --- | --- | --- | --- |
| P2.1 | Confidence scoring from evidence; impact scoring from the dependency graph | knowledge | M | P1.7 | Known-evidence fixtures give expected scores (T1) |
| P2.2 | Tiering: auto-accept, provisional, review, hidden, with thresholds from env | knowledge | S | P2.1 | Table-driven boundary cases (T1) |
| P2.3 | Review queue service: impact × uncertainty ranking, bulk actions, diff-only re-review | knowledge | M | P2.2 | Ranking order, bulk effects, diff content (T1) |
| P2.4 | Spot-check sampler and threshold recalibration job (can defer to R2) | knowledge | S | P2.3 | Sampling rate and recalibration maths (T1) |
| P2.5 | Semantic store, in-house and the source of truth: entities, dimensions, metrics, join paths, synonyms from vocabulary, owning domain | semantic | L | P1.7 | Validation rejects broken joins and unknown columns (T1) |
| P2.6 | Metric drafting from query logs (can defer to R2) | semantic | M | P2.5, P0.5 | Replayed responses; drafts never auto-certified (T1) |
| P2.7 | Certification workflow: only the owning Domain Head certifies; every change audited | semantic | S | P2.5, P0.11 | Non-owners refused; audit entries written (T1) |
| P2.8 | Three-level cards; Qdrant adapter with hybrid search | adapters/vector\_qdrant | M | P0.4, P2.5 | Contract suite (T2, T3) |
| P2.9 | Value index for low-cardinality columns | knowledge | S | P2.8 | “Pune” resolves to the right column (T1) |
| P2.10 | UI: Review queue (ranked list, evidence panel, bulk approve, diff view) | web | M | P2.3 | Components with MSW (Vitest) |
| P2.11 | UI: Semantic catalog editor with Domain Head certification (can defer to R2) | web | M | P2.5, P2.7 | Form validation and permissions (Vitest) |
| P2.12 | Cube spike on the ClickHouse seed: about 10 certified metrics, 30 golden questions, fan-out cases, security context from the user's role, latency and EXPLAIN cost | semantic | M | P2.5 | Spike report against the adoption checklist |
| P2.13 | Cube model generator: compiles the semantic store into `CUBE_MODEL_DIR` on every certified change; Cube added to the integration compose file | semantic | M | P2.12 | Snapshot of generated models (T1); Cube loads them (T3) |

## Phase 3 — Query plane L0/L1 and memory

P3 delivers the main path: metric questions answered on ClickHouse through the query IR in two or three small-model calls, with follow-ups handled from memory. This is the first phase that shows the token savings.

**Exit gate:** golden set v1 runs, and its accuracy and tokens per answer are recorded against today's Architecture 1 app as the baseline.

| ID | Task | Module | Size | Depends on | Tests (tier) |
| --- | --- | --- | --- | --- | --- |
| P3.1 | QueryIR schema and `validate_ir` | query | S | P2.5 | Property-based invalid inputs (T1) |
| P3.2 | Router and input guard (small model) | query | M | P0.5 | Replayed lane decisions; injection samples (T1) |
| P3.3 | Hierarchical retrieval with per-stage token budget; compact schema renderer; join path from the graph | query | L | P2.8, P2.9 | Retrieval recall on fixtures; budget never exceeded (T1) |
| P3.4 | IR generation using the `query-ir-generation` skill from `SKILLS_DIR` | query | M | P3.1, P3.3 | Replayed generation; schema-valid output (T1) |
| P3.5 | Planner and `CubeCompiler` adapter: IR to Cube query, Cube's generated SQL fetched for validation, security context from the Principal | query, compilers | M | P3.1, P2.13 | IR-to-Cube-query snapshots (T1); executes through Cube on seed (T3) |
| P3.6 | Validator: AST parse of the generated SQL, allow-list, role policy, LIMIT, EXPLAIN cost | query | M | P3.5 | Forbidden-query fixtures (T1); EXPLAIN limits (T3) |
| P3.7 | Executor under the user's database role; summariser; chart-spec picker | query | M | P3.6, P0.11 | Summary maths and chart choice (T1); row policies (T3) |
| P3.8 | Composer and output guard (every number checked) | query | M | P3.7 | Unfaithful narrative is rejected (T1) |
| P3.9 | Memory: event log, working-set projection, IR delta merge | memory | M | P0.4 | Replay to a sequence number; delta merge cases (T1, T2) |
| P3.10 | Semantic cache (IR hash) and result cache (query hash + freshness) | query | S | P3.5 | Hit, miss, staleness (T1) |
| P3.11 | Streaming `ROUTE_ASK` endpoint with lane and status events | app | M | P3.2–P3.10 | Event sequence with fakes (T1) |
| P3.12 | Golden set v1 (about 100 ClickHouse questions) and eval runner | evals | M | P3.11 | Runs in replay (T4) and live (T5) |

## Phase 4 — React web app: chat

P4 starts after P3: with a single developer the backend path comes first, so the UI is built against a working endpoint. MSW mocks generated from the route config still back the component tests. The chat page renders answer blocks through a registry, so new block types (forecast, finding, agent plan) plug in later without touching the page.

**Exit gate:** browser smoke journeys pass in replay mode: ask, stream, follow-up, show query, give feedback.

| ID | Task | Module | Size | Depends on | Tests (tier) |
| --- | --- | --- | --- | --- | --- |
| P4.1 | Chat page: message list, streaming renderer (transport from `UI_STREAM_TRANSPORT`), stop and retry | web | M | P0.10 | Stream parsing, cancel (Vitest) |
| P4.2 | Answer-block registry with first blocks: narrative, data table, chart (renderer chosen by chart spec), “show query” panel | web | M | P4.1 | Each block from fixtures; unknown block falls back (Vitest) |
| P4.3 | Sessions: history list, follow-up chips, resume a session | web | S | P4.1, P3.9 | Session restore (Vitest) |
| P4.4 | Feedback: thumbs, correction text, sent as runtime feedback | web, app | S | P4.2 | Payload shape (Vitest, T1) |
| P4.5 | Empty, loading, error, partial-answer and abstain states | web | S | P4.2 | State snapshots (Vitest) |
| P4.6 | Accessibility and responsive pass; locale, number and currency formatting from `UI_*` settings | web | S | P4.2 | axe checks in component tests (Vitest) |
| P4.7 | Browser smoke journeys | tests/e2e | S | P4.1–P4.6, P3.11 | Playwright (T4) |

## Phase 5 — Multi-engine: L2 fallback, Postgres, MongoDB, Cassandra, federation

P5 widens coverage: questions the semantic layer can't express go to the L2 raw-SQL lane, and the remaining engines get adapters and compilers. Each engine is its own task, so they can be built in parallel or dropped.

**Exit gate:** contract suites are green on all four real engines. The golden set has a section per engine, each with a recorded baseline.

| ID | Task | Module | Size | Depends on | Tests (tier) |
| --- | --- | --- | --- | --- | --- |
| P5.1 | L2 lane: frontier SQL generation over the pruned schema, with `sql-fallback-*` skills | query | M | P3.3, P3.6 | Replayed generation; validator applied (T1) |
| P5.2 | Repair loop: fixes in code first, then at most `QUERY_REPAIR_MAX` LLM attempts | query | M | P5.1 | Known-broken queries repaired without LLM (T1) |
| P5.3 | Postgres through Cube: Cube data source, generated models, execution with row-level security | compilers, adapters/src\_postgres | S | P1.4, P3.5 | IR-to-Cube snapshots (T1); RLS enforced (T3) |
| P5.4 | MongoDB adapter: schema inference, own pipeline compiler, stage allow-list | adapters/src\_mongodb | L | P0.4, P3.5 | Snapshots; forbidden stages (T1); contract (T2, T3) |
| P5.5 | Cassandra adapter: metadata, supported query patterns, partition-key check, rerouting | adapters/src\_cassandra | M | P0.4 | Refusal and reroute cases (T1); contract (T3) |
| P5.6 | Cross-engine planner: DuckDB joins below `FEDERATION_ROW_CAP`, Trino adapter above it (`TRINO_*`) | query, adapters/fed\_trino | L | P5.3, P5.4 | Split-and-join fixtures and cap switch (T1); two-engine join on each path (T3) |
| P5.7 | Add MongoDB, Cassandra and Trino to the integration compose file and seed data | tests/infra | S | P5.4, P5.5, P5.6 | Seed loads (T3) |
| P5.8 | UI: engine badge, “why rerouted” note, query panel per dialect | web | S | P4.2 | Block variants (Vitest) |

## Phase 6 — Governance gateway, MCP server and orchestration

P6 builds the governed path before any agent exists, so no agent ever runs ungoverned. It also adds the orchestrator port and the shared task board that the orchestrator, agents and Laya work from.

**Exit gate:** the eight gateway scenarios pass (allowed call, Hermes shell attempt, over-scoped delegation, role denial, side effect held for approval, budget exhausted, expired token, Hermes started with `APP_ENV=prod`).

| ID | Task | Module | Size | Depends on | Tests (tier) |
| --- | --- | --- | --- | --- | --- |
| P6.1 | Capability registry with Pydantic contracts for every agent-facing tool | governance | M | P3.11 | Registry introspection; contract shapes (T1) |
| P6.2 | Tool gateway: token check, allow-list, role policy, argument validation, result masking, budgets, audit | governance | L | P6.1 | One test per check, plus the eight scenarios (T1) |
| P6.3 | Policy file and evaluator (YAML; OPA or Cedar adapter optional) | governance | M | P6.2 | Deny-by-default; versioned decisions (T1) |
| P6.4 | Token service: issue, verify, revoke, TTL, kill switch | governance | S | P6.2 | Expiry and revocation (T1) |
| P6.5 | Approval service: request, approve, reject, with Laya verdict attached | governance | M | P6.2 | State machine (T1) |
| P6.6 | MCP server exposing the registry through the gateway at `ROUTE_MCP` | app | M | P6.2 | MCP client round-trip in-process (T1) |
| P6.7 | Orchestrator port, TaskEnvelope, governed wrapper, in-process adapter | orchestration | M | P6.4 | Port contract suite (T2) |
| P6.8 | Hermes adapter for dev and staging: no native tools, sandbox profile, refused in production | adapters/orch\_hermes | M | P6.7 | Startup refusal (T1); contract against a Hermes test instance (T3) |
| P6.9 | Task-board projection with live notifications (Postgres LISTEN/NOTIFY) | memory | M | P3.9 | Board rebuilt from events (T1); notifications (T3) |
| P6.10 | UI: Approvals inbox; Admin pages for policies, tokens and kill switch, audit search; live Task monitor | web | L | P6.5, P6.9 | Components with MSW (Vitest) |

## Phase 7 — Insights, Laya and delivery

P7 produces the first two actionable outputs: execution mistakes and growth findings. Detectors are deterministic, so their tests are fast; only narration uses a model, and it runs from replayed responses in the default suite.

**Exit gate:** detector backtests on injected anomalies meet their recall target. Laya verdicts are audited, and the agreement eval is wired to accept and dismiss labels.

| ID | Task | Module | Size | Depends on | Tests (tier) |
| --- | --- | --- | --- | --- | --- |
| P7.1 | Finding schema, insights store, ranking | insights | S | P0.3 | Ranking order (T1) |
| P7.2 | Invariant rule engine: business rules as IR checks in versioned files | insights | M | P3.5, P7.1 | One fixture per rule type (T1) |
| P7.3 | Anomaly detection: seasonal decomposition and robust outlier tests per metric and segment | insights | M | P7.1 | Synthetic series with planted anomalies (T1) |
| P7.4 | Contribution analysis (`explain_change`) | insights | M | P3.5 | Known decompositions (T1) |
| P7.5 | Growth detectors: peer benchmarking, basket affinity, cohort and channel shifts | insights | L | P7.1 | Small synthetic datasets with known answers (T1) |
| P7.6 | Independent re-validation of evidence | insights | S | P7.2 | Tampered evidence fails (T1) |
| P7.7 | Laya v2: rule loader, evaluator, verdict audit; env defaults overridden per domain by that domain's Domain Head | insights | M | P7.6, P0.11 | Table-driven verdicts; money never auto-approves; only the Domain Head changes thresholds (T1) |
| P7.8 | Narration with the `insight-narration` skill | insights | S | P0.5 | Replayed responses; numbers checked (T1) |
| P7.9 | Delivery: digest builder; `send_digest` and `create_ticket` behind approvals | insights | M | P6.5 | Held until approved (T1) |
| P7.10 | Celery Beat sweeps from `INSIGHTS_SCHEDULE_CRON` on the `insights` queue | insights, jobs | S | P7.2–P7.9 | Eager tasks and schedule parsing (T1); end-to-end sweep (T4) |
| P7.11 | UI: Insights inbox (filter by type, verdict, impact); finding detail with evidence, verdict, accept or dismiss; digest preview; Domain Head threshold editor | web | L | P7.1, P7.7 | Components and permissions with MSW (Vitest) |

## Phase 8 — Forecasting

P8 delivers the third output: forecasts of financial and growth metrics, published only when they beat a seasonal-naive baseline. Model tests use short synthetic series with known trend and seasonality, so they run in seconds; full backtests on real history run nightly.

**Exit gate:** forecasts for the certified metrics publish with intervals and backtest error. Any series that fails to beat the baseline publishes the baseline, flagged.

| ID | Task | Module | Size | Depends on | Tests (tier) |
| --- | --- | --- | --- | --- | --- |
| P8.1 | Series builder over certified metrics and their hierarchy | forecast | M | P2.5, P3.5 | Series shape and gaps (T1) |
| P8.2 | Model set behind a `ForecastModel` port: seasonal-naive, ETS, ARIMA, gradient boosting | forecast | M | P8.1 | Recovers known synthetic patterns (T1) |
| P8.3 | Rolling-origin backtests and model selection; fold count from env | forecast | M | P8.2 | Selection logic on fixtures (T1); full backtest nightly (T4) |
| P8.4 | Hierarchical reconciliation | forecast | M | P8.3 | Children sum to parents (T1) |
| P8.5 | Publish gate and prediction intervals from `FORECAST_INTERVALS` | forecast | S | P8.4 | Baseline fallback when beaten (T1) |
| P8.6 | Scenario runner (parameter changes, recomputed) | forecast | M | P8.5 | Scenario deltas (T1) |
| P8.7 | Forecast explanation with the `forecast-explainer` skill | forecast | S | P0.5 | Replayed responses; intervals always mentioned (T1) |
| P8.8 | UI: Forecast explorer (series picker, fan chart with intervals, backtest error, scenario controls) and a forecast answer block for chat | web | L | P8.5, P4.2 | Components with MSW (Vitest) |

## Phase 9 — Agents and skills registry

P9 adds the only LLM loops in the system: the Analyst for L3 questions and background investigations, and the Growth Advisor. Both run on the governed path from P6, read the task board through scoped views, and are tested by replaying recorded trajectories, so agent tests stay fast and deterministic.

**Exit gate:** the L3 golden set passes in replay, and no run exceeds its step or token budget. The Growth Advisor never produces a suggestion without a test design.

| ID | Task | Module | Size | Depends on | Tests (tier) |
| --- | --- | --- | --- | --- | --- |
| P9.1 | Skills registry: versions, content hash, status, eval scores; promote and rollback | skills | M | P0.2 | Lifecycle transitions; hash mismatch rejected (T1) |
| P9.2 | Skill loader with progressive disclosure (`list_skills`, `load_skill`) | skills | S | P9.1 | Only active skill loaded (T1) |
| P9.3 | Agent runtime loop: scoped reads, step and token budgets, circuit breaker, partial answers | orchestration | L | P6.7, P6.9 | Budget stop and partial answer on fakes (T1) |
| P9.4 | Analyst agent with the `root-cause-analysis` skill; L3 lane wiring | agents | L | P9.3, P7.4 | Replayed trajectories: tool order, budget, final answer (T1) |
| P9.5 | Growth Advisor agent with `growth-playbooks` | agents | M | P9.3, P7.5 | Replayed trajectories; test design always present (T1) |
| P9.6 | Delegation with narrowing rights, depth from `GOV_DELEGATION_MAX_DEPTH` | orchestration | S | P9.3 | Over-scoped child refused (T1) |
| P9.7 | Metadata Steward agent (optional, only if ingestion leftovers stay large) | agents | M | P9.3, P2.3 | Proposals only, never applied (T1) |
| P9.8 | Agent evals: L3 golden cases, trajectory checks, cost per answer | evals | M | P9.4 | Replay (T4); live sample (T5) |
| P9.9 | UI: L3 progress view (plan steps from the task board), agent trace viewer, agent-plan answer block; Admin skills page (versions, promote, rollback) | web | M | P9.1, P6.9 | Components with MSW (Vitest) |

## Phase 10 — Scion and production hardening

P10 decides where production background jobs run and makes the system ready for real users. Scion starts with a short spike because its Hub API details are unverified; if it is not approved, production keeps the in-process orchestrator with a job queue, which is one setting (`ORCH_BACKGROUND`).

**Exit gate:** governance review signed off, and a recorded decision on Scion versus in-process for production background jobs.

**Decision (2026-12-08):** production background jobs stay in-process (`ORCH_BACKGROUND=in_process`), run by a separate worker (P10.9). Scion only runs LLM agent harnesses, and our background jobs are deterministic Python (P10.1 report). P10.2 is parked until agents need shell or code-execution tools; P10.3 is dropped.

| ID | Task | Module | Size | Depends on | Tests (tier) |
| --- | --- | --- | --- | --- | --- |
| P10.1 | Scion spike against a staging Hub: verify the API, templates, log streaming, skills discovery per harness | orchestration | M | P6.7 | Spike report with findings |
| P10.2 | *Parked (decision 2026-12-08, `spikes/scion/REPORT.md`).* Scion adapter: template rendering, MCP config with a scoped token, results only via `submit_result` | adapters/orch\_scion | L | P10.1 | Port contract suite (T2 fake, T3 staging Hub) |
| P10.3 | *Dropped (decision 2026-12-08: Scion runs LLM agents, so deterministic jobs can't give the same results).* Run the background suites (sweeps, forecasts, ingestion) on Scion and in-process and compare | orchestration | M | P10.2 | Same results on both (T4) |
| P10.4 | Production profiles: secret-manager injection of the same `.env` keys; startup validation | config | S | P0.2 | Missing secret fails startup (T1) |
| P10.5 | Load and cost tests; budget alerts; cost dashboard data | observability | M | P0.6 | Load profile run before release (T4) |
| P10.6 | Security review: gateway penetration tests, injection through poisoned database values, PII leakage checks | governance | M | P6.2 | Attack fixtures added to the T1 suite |
| P10.7 | Release gates: eval thresholds in CI, canary rollout, rollback runbook | ci | S | P9.8 | Gate blocks a regressed build (T0) |
| P10.8 | UI: Observability and cost page (by lane, model, user); Evals page (runs, regressions, cases) | web | M | P10.5 | Components with MSW (Vitest) |
| P10.9 | Background worker: the background lane runs in its own worker process (API only submits and reads); background kinds safe to rerun, tasks cut off by a restart retried; scheduled jobs fire once across replicas | orchestration, app | M | P6.7 | Restart mid-task retries it; two workers fire a schedule once (T1, T3) |

## UI architecture: a config-driven React app

The web app is a shell plus feature modules, and the runtime config decides what appears. Screens, navigation, answer blocks, charts and themes are registered rather than hardcoded, so a feature can be added, hidden or replaced without editing the shell.

### Stack

| Concern | Choice |
| --- | --- |
| Build and language | Vite, React, TypeScript |
| Routing | React Router, routes generated from enabled features and guarded by role |
| Server state | TanStack Query, with keys built from the route config |
| Auth | In-house: access token in memory, refresh through `ROUTE_AUTH`, silent renewal, role guards |
| Streaming | One transport hook; SSE or WebSocket chosen by `UI_STREAM_TRANSPORT` |
| Components | Radix UI primitives (headless, imported per component) styled with Tailwind and design tokens; no hardcoded colours |
| Charts | Chart.js (canvas, tree-shakable) behind the `ChartRenderer` interface for bar, line, area and scatter; uPlot for dense time series and forecast interval bands; chosen by `UI_CHART_RENDERER` and the chart spec |
| Tables | TanStack Table (headless) with TanStack Virtual above `UI_TABLE_VIRTUALIZE_AFTER` rows |
| Forms | Generated from JSON Schema served by the backend (sources, policies, metrics, users) |
| Tests | Vitest, Testing Library, MSW, axe; Playwright only for smoke journeys |

All chart, table and primitive libraries are loaded per feature with code splitting, so the chat page doesn't pay for the admin screens.

### Extension points

1. **Feature modules.** Each feature (chat, review, semantic, insights, forecasts, approvals, admin, evals) exports its routes, nav item and permissions. `UI_FEATURES` turns them on or off; the user's role hides what they can't use.
2. **Answer-block registry.** Chat renders blocks by type: narrative, table, chart, query, forecast, finding, agent plan, approval request. A new block type registers a component; unknown types fall back to a safe JSON view.
3. **Chart renderer registry.** The backend sends a chart spec, never a picture. Swapping the chart library is one registry change.
4. **Schema-driven forms.** Admin and editor forms render from JSON Schema the backend serves, so a new source type or policy field needs no frontend change.
5. **Theming and locale.** Design tokens per theme from `UI_THEME`; number, date and currency formatting from `UI_DEFAULT_LOCALE` and `UI_CURRENCY`.
6. **One API client.** Every call goes through `api.url(<route key>)`, built from the runtime config; components never build URLs.

### Screens by phase

| Screen | Users | Phase |
| --- | --- | --- |
| Sources and catalog browser | Data engineers | P1 |
| Review queue; semantic catalog editor | Data stewards, metric owners | P2 |
| Chat with sessions and feedback | Business users | P4 |
| Approvals inbox; policy, token and audit admin; task monitor | Approvers, platform admins | P6 |
| Insights inbox and finding detail | Business owners | P7 |
| Forecast explorer | Finance, planning | P8 |
| L3 progress and agent trace; skills admin | Analysts, platform admins | P9 |
| Observability, cost and evals | Platform team | P10 |

## Decisions

All eight open decisions are settled. The phase tables, `.env.example` and UI stack above already reflect them.

| Decision | Choice | Effect on the plan |
| --- | --- | --- |
| Python dependencies and job queue | `uv`; Celery, with Celery Beat for schedules | P0.1 uses `uv` with a lockfile. Background jobs run on Celery workers; schedules come from the `*_CRON` keys through Beat. `CELERY_*` keys added. |
| Semantic layer | Cube Core for now, behind the `QueryCompiler` port. The in-house semantic store stays the source of truth and generates Cube models. | P2.5 reworded; P2.12 Cube spike and P2.13 model generator added. P3.5 and P5.3 become the `CubeCompiler` adapter. MongoDB and Cassandra keep their own compilers. `CUBE_*` keys added. |
| Charts and UI primitives | Chart.js (canvas, tree-shakable) behind `ChartRenderer`; uPlot for dense time series and forecast bands; Radix primitives with Tailwind tokens; TanStack Table and Virtual for large tables | UI stack table updated. |
| Identity | In-house auth through APIs: users, roles, hashed passwords, short-lived access tokens with refresh tokens | New tasks P0.11 (auth service) and P0.12 (login and user admin). `AUTH_*` keys replaced; `ROUTE_AUTH` added. The mapping from app roles to database roles is stored in-house. |
| Federation | Trino is available | P5.6: DuckDB joins below `FEDERATION_ROW_CAP`, Trino above it. The Trino adapter is now required. `TRINO_*` keys added. |
| Owners | Domain Heads certify metrics and own Laya thresholds for their domain | P2.7 and P7.7 updated; threshold editing in the UI is restricted to Domain Heads and audited. |
| Models | Claude Haiku for the small tier; Claude Sonnet for the frontier tier | Model IDs live only in `LLM_SMALL_MODEL` and `LLM_FRONTIER_MODEL`, so upgrades are a config change. Confirm the exact IDs on your approved list. |
| Team | Single developer | P4 follows P3 instead of running alongside it. Work is grouped into four releases (see the next section). |
