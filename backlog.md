# Backlog

Open items as of 2026-12-07 (built through P9.9). Each has a short fix. Priority: **P1** do
next, **P2** before the next release gate, **P3** when convenient.

## Owner actions (only you can do these)

| # | Item | Priority | Fix |
|---|---|---|---|
| O1 | Unpushed commits | P1 | `git push` — everything since the last push is only on this machine. |
| O2 | No metric is certified (0 of 18); every answer says "not certified yet" | P1 | A Domain Head certifies the first ~10 (proposed list in `spikes/cube/REPORT.md`) through the semantic API's certification endpoint. Answers drop the caveat; eval reports start counting certified coverage. Forecasts need it too: every series in `forecast/series.yaml` is skipped until `orders.revenue` and `orders.order_count` are certified. |
| O3 | Architecture 1 baseline is empty | P1 | Run the 110 golden questions through Architecture 1 and fill `evals/baselines/architecture1.yaml` (accuracy, tokens, cost per answer, cases, date). Eval reports then compare against it — this closes the Phase 3 exit gate. |
| O4 | 12 glossary meanings unconfirmed | P2 | Review `semantic/column_glossary.yaml`, correct the meanings, re-run ingestion enrichment for the affected columns. |
| O5 | Warehouse schema in a personal repo | P2 | Confirm with your company that `testkit/seed/bronze_silver_schema.sql` (real DDL, generated data) may live in `Rahul-Varma-09/text-to-sql-harness` (private); if not, move it to a company repo or replace it with a sanitised schema. |
| O8 | Delivery has only the outbox and memory adapters | P2 | Pick the team's email (SMTP or a provider) and tracker (Jira, Linear...) and add `DigestSender` / `TicketSink` adapters behind `DELIVERY_ADAPTER`; set `DELIVERY_RECIPIENT_DOMAINS` to the company's domains. |
| O7 | Growth detector thresholds are placeholders | P2 | A Domain Head confirms `insights/growth.yaml` (peer min volume 5 flags Hyderabad on 6 orders in the seed; benchmark quantile, z thresholds, basket support, cohort sizes, channel min shift). |
| O6 | Starter invariant rules use placeholder thresholds | P2 | Review `insights/rules/starter.yaml` (discounts ≤ 20% of gross, cancellations ≤ 10%, billed ≥ 95% of booked, average order value ≥ 100, `min_sample` 5); set the real policy numbers, bump `version`, add your own rules. Findings record the rule version that found them. |

## Environment and operations

| # | Item | Priority | Fix |
|---|---|---|---|
| E1 | Dev borrows the test stack's Cube (`.env` points at `t2s-int-cube-1`, model dir `.cache/cube_model_int`) | P1 | Add a dev Cube service to compose on its own port, mounting `semantic/cube_model` with its own secret; point `.env` back at it (`CUBE_API_URL`, `CUBE_MODEL_DIR=semantic/cube_model`); you set the new `CUBE_API_SECRET`. A task card for this exists. |
| E2 | Dev and test share the `t2s_meta` Postgres catalog, so dev ingestion can invalidate golden-set replay recordings (prompts include catalog table cards) | P2 | Give the test stack its own metadata database (or seed eval runs from `seed_catalog` in memory, as the P4.7 journeys already do), so recordings depend only on the seed. |
| E3 | Test ClickHouse creeps to its 3.44 GiB memory limit after many runs ("memory limit exceeded", flaky execute failures) | P2 | Short term: `docker restart t2s-int-clickhouse-1`. Fix: raise the container's memory limit or set `max_server_memory_usage_to_ram_ratio` / per-query `max_memory_usage` in the test compose config. |
| E4 | Running API doesn't pick up backend changes | P3 | Restart it after pulls or backend edits (`make dev-api`); the web dev server hot-reloads on its own. Optional: run uvicorn with `--reload` in dev. |
| E5 | Recordings go stale when prompts, skills or the semantic model change | P3 | `make record` (test recordings) and `make eval-record` (golden set), a few cents each; then commit the new cassettes and recorded marker. Also due: the two forecast-explainer recordings (P8.7) and the Analyst, Growth Advisor and Metadata Steward trajectories (P9.4–P9.5, P9.7, `tests/trajectories/`) and the agent eval recordings (P9.8, `evals/golden/agents_v1.recorded/`, `make agent-eval-record`) are hand-written; recording real trajectories needs a live run against the stack. Due now: P7.5 added the `items` entity, so every IR prompt changed and the golden-set replay (`make test-phases`, P3) misses; the P4.7 journeys were re-keyed by hand and pass. |
| E6 | Background jobs run inside the request without a broker | P3 | Set `CELERY_BROKER_URL` (Redis) and start `make worker` for ingestion and, later, insight sweeps. |

## Product gaps

| # | Item | Priority | Fix |
|---|---|---|---|
| G2 | ~1% run-to-run variance on the golden set (a different borderline question each run; these models reject `temperature`) | P2 | Add `QUERY_ROUTER_EFFORT` / `QUERY_IR_EFFORT` / `QUERY_DELTA_EFFORT` settings (`output_config.effort`, default `medium`), try `high`, and measure over 3 recordings for accuracy vs tokens and latency; keep it only if it pays. |
| G3 | "1 rows" in answer text | P3 | Pluralise in the composer's calculation section (`harness/query/compose.py`: `1 row`, `N rows`); re-record compose cassettes. |
| G4 | After sign-in (or the forced password change) users land on Status, not Chat | P3 | In the auth pages, send users to `uiRoutes.chat` when the chat feature is enabled (the same rule as the home redirect), else Status; keep the "back to where you were" redirect first. |
| G5 | `UI_TABLE_VIRTUALIZE_AFTER` is unused (tables page instead) | P3 | Either remove the setting from all env files and the runtime config, or virtualise the table block (TanStack Virtual) above that many rows when paging is off. |
| G6 | `.env.test` logs a number-format mismatch warning at every container build | P3 | Align `.env.test` (`QUERY_NUMBER_GROUPING=indian`) and update the composer tests' expected strings, or set `UI_DEFAULT_LOCALE` to an international-grouping locale in `.env.test`. |
| G7 | Value lists in retrieval exist only after an index rebuild in the same process | P3 | Persist each dimension's known values with the value index (vector store metadata or the catalog), so a worker or second process sees them without rebuilding. |
| G10 | A child agent's tool units are capped at what its parent has left by the runtime, not by the gateway: each token has its own ledger entry, so the governed orchestrator only checks a child's units against the parent token's total | P3 | Charge every call to the token's ancestors too (`BudgetLedger.spend` over `lineage`, refusing when any ancestor is spent; ancestors' limits would need to travel in the claims), or have `GovernedOrchestrator._check_child` read the parent token's spend and cap the child at what's left. |
| G11 | The Metadata Steward's `change` proposals (a new group, description text, cardinality or number type) have no apply path: `/review/decisions` only approves or rejects, and the steward has no screen | P3 | Add `POST {ROUTE_REVIEW}/edits` (artifact id, version seen, payload fields from the same `EDITABLE` map) that saves a reviewer-authored version, and show steward proposals beside the review queue in P9.9's UI. |
| G9 | City-level forecasts are intermittent (most weeks 0 on the seed), so they are weak and reconciliation moves them a lot | P3 | Add an intermittent-demand model (Croston or SBA) behind the `ForecastModel` port and let backtests pick it; or forecast the city level monthly. Re-check on real data first: the seed's ~4 orders a week is the cause. |

## Golden set and evals

| # | Item | Priority | Fix |
|---|---|---|---|
| V1 | Coverage is uneven: orders 45 cases, vehicles 11, trips 10, fulfilment centres 7 | P2 | Add cases per metric (total, breakdown, filter, trend, top-N) for the thinner entities; aim for every metric in at least three shapes. |
| V2 | Golden set doesn't grow from real use | P2 | When P7 lands: a steward reviews thumbs-down feedback (the `feedback` stream holds question, query and correction) and promotes good ones to cases with reference SQL. |
| V3 | No held-out split (risk of tuning to the test) | P3 | Freeze `clickhouse_v1` as the regression set; new cases go to `clickhouse_v2`, with a held-out slice never used while changing prompts or skills. |
| V4 | No accuracy gate in CI | P3 | P10.7: fail the build when replay accuracy drops below a threshold; nightly live sample (`EVAL_SAMPLE=30`) on skill or model changes. |

## Remaining plan work

| Release | Tasks |
|---|---|
| R2 (in progress) | P7 insights, Laya and delivery; deferred P2.6 (metric drafting from logs) and P2.11 (semantic editor UI) |
| R3 | P1.4 Postgres source, P5 more engines (MongoDB, Cassandra rerouting, Trino joins); P8 forecasts done |
| R4 | P6.6 MCP server, P6.8 Hermes adapter (incl. the eighth gateway scenario: refusal with `APP_ENV=prod`), P9 agents and L3, P10 hardening and release gates |
