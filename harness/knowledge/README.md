# harness.knowledge

Source registry, introspection and profiling through `SourceAdapter`, incremental runs, column
grouping, relationship inference, LLM enrichment, confidence and impact scoring, tiering and
the review queue.

**Delivered in:** P1.2 (source registry), P1.5 (incremental ingestion runs), P1.6 (column
grouping), P1.7 (relationship inference), P1.8 (LLM enrichment), P1.10 (catalog browsing API), P2.1 (confidence and impact scoring), P2.2 (trust tiers), P2.3 (review queue), P2.4 (spot checks and recalibration); the rest of P1 and P2.1–P2.4, P2.9 follow.

## Public interface

| Name | Purpose |
| --- | --- |
| `SourceRegistry(sources, catalog, adapters, clock, *, connect_timeout_s, tracer=None)` | `list()`, `get(id)`, `register(id, display_name, description)`, `test_connection(id)` |
| `SourceView` | A source as the API shows it: configured / registered, adapter, host, port, user, databases, TLS (never the password), database role, analytics route, catalog metadata, latest ingest run |
| `ConnectionTest` | `ok`, scrubbed `detail`, `latency_ms`, `checked_at` |
| `SourceNotConfiguredError` | The id is not in `SOURCE_IDS` (a `NotFoundError`; the message names the env keys to add) |
| `SourceAdapterFactory` | `(source_id, SourceSettings) -> SourceAdapter`; the app resolves it from the `t2s.sources` entry points by `SOURCE__<ID>__ADAPTER` |
| `IngestionService(sources, catalog, adapters, clock, *, stages, source_stages=(), stale_after_s, tracer=None)` | `run(source_id, force=False) -> RunSummary`: introspect, detect changes, run stages for new or changed objects only |
| `ObjectStage`, `StageContext`, `ProfileStage` | Pluggable per-object work; `context.count("llm_calls")` feeds the run stats. Profiling ships now; grouping, relationships and enrichment plug in during P1.6–P1.8 |
| `SourceStage` | Work across all of a source's objects after the object stages: `run(context, objects, changed)`, `changed=None` meaning everything |
| `RelationshipStage(*, overlap_sample_rows, min_overlap, min_confidence, query_log_lookback, query_log_limit)` | Infers relationships and stores one `relationship` artifact each |
| `Schema`, `infer_candidates`, `score`, `noisy_or`, `Candidate` | The pure inference: candidates with their evidence, and how evidence becomes confidence |
| `observed_joins(statements, *, engine, columns) -> ObservedJoins`, `ColumnRef`, `dialect_for` | Equi-joins in a query log (sqlglot), counted per statement |
| `EnrichmentStage(llm, *, batch_columns, sample_values, max_tokens)`, `input_hash` | Batched, hash-gated LLM descriptions and groups for columns the rules left ungrouped |
| `CatalogBrowser(catalog)` | `objects(source_id)`, `object(source_id, namespace, name)`, `relationships(source_id)`: read views (`ObjectSummary`, `ObjectDetail` with `ColumnView`s, `RelationshipView` with evidence); hidden artifacts left out |
| `ConfidenceModel.default(min_overlap=...)`, `Combine`, `Gate`, `CAP` | Confidence from an artifact's evidence, the same for every stage and run |
| `impacts(artifacts)` | Impact of every join, column group and description from the inferred join graph |
| `ScoringStage(model, tiers)`, `TierPolicy` | Last source stage: rescores open artifacts and puts each in its trust tier; a version only when a score or tier changes |
| `ReviewQueue(catalog, clock)` | `page(source_id=, kind=, limit=, offset=)`, `item(id)`, `decide(items, Decision, actor=, note=)`: the ranked queue and bulk decisions; `leftovers(source_id, kind=, statuses=, limit=, offset=)` (P9.7): what ingestion left unsettled (`LEFTOVER`: provisional, review, hidden; stale ones left out), ranked the same way, read-only |
| `ReviewItem`, `ReviewPage`, `ReviewDiff`, `FieldChange`, `DecisionItem`, `DecisionResult`, `priority` | Queue views, re-review diffs, decision inputs and outcomes |
| `Progress`, `upsert_in_batches`, `EMBED_BATCH` | Progress of a long rebuild for a progress bar: totals announced up front (`expect`), batches counted as embedded (`advance`) |
| `ValueIndex.plan(dimensions)` / `apply(plan, progress)` | A value rebuild split in two, so the amount to embed is known before embedding (`rebuild` does both) |
| `Calibrator(catalog, clock, ...)`, `CalibrationReport`, `recommend_high`, `recommend_low`, `wilson` | Tier threshold recommendations from reviewed decisions; `record` stores them as a `calibration` artifact |
| `STALE`, `is_stale` | Payload flag stages set when hiding an artifact whose subject is gone or no longer matches |
| `RunSummary` | The finished run plus which objects were new, changed, unchanged, removed and processed |
| `ColumnGroupStage(*, status_max_distinct, min_confidence)` | Groups each column of new or changed objects and stores one `column_group` artifact per grouped column |
| `classify(ColumnFacts, *, status_max_distinct) -> Grouping`, `type_family` | The pure rule engine: group, confidence, and the signals behind it |
| `object_hash`, `schema_hash` | Definition hashes: shape only, never the row count |
| `SourceNotRegisteredError`, `RunInProgressError` | Ingest needs a registered source; one run per source at a time |
| `secrets_in`, `scrub` | The strings that must never be output (a source's password); replace them |

## Rules

- **Connection details come only from settings** (`SOURCE_IDS`, `SOURCE__<ID>__*`, injected
  from the secret manager in production). Registering records catalog metadata for a
  configured source; connection properties are never stored, accepted over the API, and the
  password is never returned.
- **Plain connection properties.** Each source is `SOURCE__<ID>__ADAPTER`, `HOST`, `PORT`, `USER`,
  `PASSWORD`, `DATABASE` (comma-separated; the first is the default), `SECURE`, `ROLE`,
  `ANALYTICS_ROUTE`. Empty means not set; each adapter says which it needs. The memory adapter
  takes none.
- **Secrets never echoed.** Views show host, port, user and databases, never the password. Every
  connection-test detail and failed-run error, including exceptions raised while building or
  calling the adapter, is scrubbed of the password.
- **A failed connection is a result, not an error.** Unreachable sources, timeouts
  (`INGEST_CONNECT_TIMEOUT_S`), uninstalled adapters and adapter crashes all return
  `ok=false` with a reason.
- A registered source later removed from settings stays listed with `configured=false`.
- Connection tests are traced as `knowledge.test_connection` with `t2s.source_id`.

## Incremental ingestion

- A run introspects the source and compares each object's definition hash with the stored
  one: **new** and **changed** objects run every stage; **unchanged** ones only refresh what
  introspection reports (e.g. the row count); missing ones are marked **removed**.
- **Data volume is not a change.** The row count is left out of the hash, so new rows alone
  re-run nothing. `force=True` re-runs every object (e.g. to refresh profiles).
- **One broken object doesn't stop a run.** A `QueryFailedError` while profiling (a view
  whose declared types drifted from its target) is counted as `profile_failed` and logged;
  an unreachable source still fails the run.
- **Failure-safe.** An object's new hash is stored only after all its stages succeed, so a
  run that fails part-way leaves the unfinished objects "changed" and the next run retries
  exactly those. The failed run records the (scrubbed) error and its partial stats.
- **No overlap.** One run per source at a time; a `running` run older than
  `CELERY_TASK_TIME_LIMIT_S` is marked abandoned and a new one starts.
- **Stats** on every run: objects, new, changed, unchanged, removed, processed,
  `llm_calls` (0 when nothing changed: the P1 gate), plus each stage's own counters.
- Traced as `knowledge.ingest`, with one `knowledge.<stage>` span per object and stage.
- `POST <prefix><ROUTE_SOURCES>/{id}/runs` (`{"force": true}` optional) starts a run through
  `harness.jobs`: queued on Celery when `CELERY_BROKER_URL` is set (202 with a job id; follow
  the source's `last_run`), otherwise run in the request (200 with the run). Beat ingests every
  registered source on `INGEST_SCHEDULE_CRON`.
- Catalog reads (engineers, stewards, domain heads, analysts, admins): `GET .../{id}/objects`,
  `GET .../{id}/objects/{namespace}/{name}`, `GET .../{id}/relationships`. Readers may also list
  sources (without passwords); registering, testing and running stay with engineers and admins.

## Naming styles

Warehouses mix conventions (`fc_code` in a master, `fccode` in its raw copy, `fcCode` in a
flattened payload). `harness.knowledge.naming` makes them comparable:

- **Joins** compare names by `match_key` (lower-case letters and digits): `fccode`, `fc_code`,
  `fcCode` and `FC_CODE` are one name. Glued names ending in `id`, `key` or `code` are
  identifier candidates; only one that matches a real key becomes a join, and the evidence
  says how it was spelled (`fccode is sz_fc_master's key (spelled fc_code there)`).
- **Grouping** reads words, so each run learns a `Vocabulary` from the source's names that
  show their boundaries (separators, camelCase) plus the rules' own words, and splits glued
  names with it: `appstatuscode` -> `app_status_code`, `isactive` -> `is_active`. The rules
  match the normalised name (`ColumnFacts.canonical`); the column keeps its real name
  everywhere. Learned words that are other words glued together (`vehicletype`) are dropped
  so they don't block splits; the rules' words (`payload`, `pincode`) are kept.

## Column grouping

Every column gets one of eight groups. Five need special handling (audit, id, money, status,
datetime); three cover the rest, so a column is rarely left unlabelled: **measure**
(quantities that add up), **text** (prose and payloads, kept out of filters and prompts) and
**attribute** (descriptive values to group or filter by).

Rules score evidence from five places: the column **name** (split on separators and camelCase,
so `hdDeliveredShipmentsVolumn` reads as hd, delivered, shipments, volumn), its **type family**
(engine-neutral: ClickHouse, Postgres and SQLite types map to int, decimal, float, string,
bool, date, datetime, uuid, enum), **primary-key** membership, the **profile** (distinct
count) and **sampled values** (the profile's most frequent values). The highest total wins;
ties go by precedence audit > id > money > status > datetime > measure > text > attribute.

| Group | Typical evidence |
| --- | --- |
| `audit` | `created_at`, `updated_by`, `etl_*`, and load times prefixed by their system (`crm_loaded_at`, `oms_updated_at`, `last_updated_ts`) with a fitting type |
| `id` | `id`, `*_id`, `*_key`, `*_code` (not status codes), `uuid`; primary key; never float, date or bool |
| `money` | an amount word (`amount`, `price`, `cost`, `value`, `incentive`, `total`...) on a number (or numbers stored as text), and no rate or count word (`rate`, `pct`, `quantity`, `orders`, `trips`, `km`...) |
| `status` | `status`, `*_state`, `is_*`, `has_*`; booleans and enums; at most `INGEST_STATUS_MAX_DISTINCT` values |
| `datetime` | temporal types; time-like names add confidence (`LogDate` too) |
| `measure` | a quantity word (`count`, `qty`, `volume`, `weight`, `km`, `duration`, `percent`, `rate`, `score`, `crates`, `orders`...), also glued (`returnqty`), on a number or numbers stored as text |
| `text` | `payload`, `details`, `json`, `comment`, `remarks`, `address`...; or sampled values that are long (80+ characters) or JSON-shaped |
| `attribute` | `name`, `city`, `type`, `category`, `brand`, `channel`, `email`...; numbers that label (`pincode`, `latitude`, `year`, `rank`); any text column with few values. Never a key or a date-named column |

Below `INGEST_GROUP_MIN_CONFIDENCE` a column is left for LLM enrichment (P1.8), which chooses
among the same eight (prompt version 2): bare numbers with no telling name, dates stored as
text, and text with many values and no telling name.

**The column glossary.** The rules know general words; a business has its own. A data
steward lists them in `INGEST_GLOSSARY_FILE` (`semantic/column_glossary.yaml`): each entry is
a `term` (snake_case words), the `group` it means and a one-sentence `meaning`. A term matches
a column whose normalised name contains its words in order, in any naming style; the longest
term wins (`night_window` over `window`); the match is strong evidence (0.7) whose detail is
the meaning, and the glossary's words also teach the naming vocabulary (`formfactor` splits
on them). The file is validated at startup: an unknown group, a duplicate term or a missing
meaning stops the app with the reason. Edits apply on the next forced run.

**Integer flags.** `is_*` and `has_*` stored as integers (ClickHouse `UInt8`) are statuses,
like booleans, even when the column can't be profiled.

**Numbers stored as text.** A text column whose sampled values are all numbers, that isn't a
key, status, time or a code kept as text on purpose (a contact, pincode or OTP fragment anywhere
in the name, or whole numbers all of one length of 6+ digits: phones, account numbers), is also
proposed as a `numeric_text` artifact in the review queue (`updated_by=rules:column_types`):
approving it confirms the type is wrong, rejecting it says text is intended. The catalog marks
the column (`ColumnView.numbers_as_text`) unless the flag was rejected; it is hidden when the
values stop being numbers. Values are re-read when an object changes or on a forced run.

Each grouped column is an artifact (`kind="column_group"`, subject
`<namespace>.<object>.<column>`, status `proposed`) whose evidence lists the rules that
fired. Re-runs that reach the same conclusion create no new version and keep a reviewer's
decision; a column that stops matching or disappears is **hidden** with the reason, never
deleted. Run stats count `grouped`, `ungrouped`, `groups_hidden` and `numeric_text`.

## Relationship inference

A **source-level stage**: relationships span objects, so it runs once per run after the
object stages, over every current object. It runs only when an object was new, changed or
removed, on `force`, or when the previous run did not succeed (it may never have run).

| Evidence | Score | Example |
| --- | --- | --- |
| `declared_fk` | 0.95 | Postgres foreign keys (`SourceObject.foreign_keys`; ClickHouse has none) |
| `name_match` | 0.6 | `orders.store_id` → `stores.store_id`, the identity column of exactly one object |
| `entity_name` | 0.55 | `orders.user_id` → `users.id` (`<entity>_id` → `<entities>`) |
| `name_suffix` | 0.5 | `categories.parent_category_id` → `categories.category_id` (longest key suffix) |
| `query_log_join` | 0.5, 0.75, 0.875… capped at 0.9 | `ON s.store_id = o.store_id` in 1, 2, 3… logged statements |
| `value_overlap` | share of sampled distinct child values found in the parent | `SourceAdapter.value_overlap` |

- An object's **identity column** is its sole primary key, or a unique (per profile)
  `<entity>_id` / `id` column. ClickHouse primary keys are sort keys (`orders` sorts by
  `ordered_at, order_id`), so uniqueness comes from the profile.
- Name rules need identifier-like names (`*_id`, `*_key`, `*_code`) and the same type family
  on both sides. A key name owned by several objects matches none of them.
- Observed joins point from the non-identity (or non-unique) side to the identity side;
  key-to-key joins (1:1) have no direction and are counted as `joins_ambiguous`.
- **Confidence** is a noisy-OR of the scores. Overlap at or above `INGEST_OVERLAP_MIN_RATIO`
  adds half its score; below it, confidence is multiplied by the overlap, so a shared name
  over disjoint values is rejected. Below `INGEST_RELATIONSHIP_MIN_CONFIDENCE` nothing is
  proposed.
- **Artifacts**: `kind="relationship"`, subject `<child ns.obj.col>-><parent ns.obj.col>`,
  payload `from`, `to`, `cardinality` (`many_to_one` or `one_to_one`), `join`. Re-runs with
  the same conclusion add no version and keep a reviewer's decision; relationships that lose
  their evidence or a column are **hidden** with the reason.
- **Incremental data checks**: overlap is measured again only for pairs touching a changed
  object (every pair on `force`); other pairs reuse the recorded overlap evidence as observed.
- The query log is read for `INGEST_QUERY_LOG_LOOKBACK_DAYS` (at most `INGEST_QUERY_LOG_LIMIT`
  statements); unparseable statements are skipped, and a log the role can't read is noted
  (`query_log_unavailable`), not fatal.
- Run stats: `relationships`, `relationships_rejected`, `relationships_hidden`,
  `overlap_checks`, `query_log_statements`, `query_log_unparsed`, `joins_ambiguous`.
- An identity column owned by several objects goes to the one that isn't a working copy
  (`_temp`, `_test`, `_tmp`, `_bak`, `_old`, `_local`, `_copy`, `_01`, `_v2`), so
  `sz_trip_temp.trip_id` joins `sz_trip.trip_id`; otherwise the name is left to other evidence.
- On the seed (the warehouse's bronze/silver schema on ClickHouse, no declared keys) it finds
  all 129 known joins; the only extras are materialized views' key columns and raw-layer
  joins (`fccode`) the query log shows.

## LLM enrichment

A source-level stage that runs **every run** and decides for itself what needs a call.

- **Hash gate.** Per object: `input_hash(object_hash, ungrouped columns)` plus the prompt
  version. The object's `description` artifact records the hash it was written from; equal
  hash, no call. Data never enters the hash, so neither new rows nor `force` re-call the LLM.
  A second run without a schema change makes **zero** calls (the P1 gate).
- **Batched.** Objects needing work are cut into units of at most `INGEST_ENRICH_BATCH_COLUMNS`
  columns and packed in order into as few requests as fit. Small tier, `purpose="enrichment"`,
  structured output (`RESPONSE_SCHEMA`), `INGEST_ENRICH_MAX_TOKENS` output tokens.
- **What is sent.** Object and column names, native types, nullability, database comments,
  rule groups, distinct and null statistics and up to `INGEST_ENRICH_SAMPLE_VALUES` frequent
  values per column (truncated to 40 characters). **Sample values leave the source:** set it
  to 0 where column values must not reach the LLM provider.
- **What comes back** becomes artifacts with `llm` evidence (model, prompt version),
  `updated_by="llm:enrichment"`, status `proposed`:
  - `description` for each object (`subject` `ns.obj`, payload `text`, `input_hash`) and each
    column (`ns.obj.col`);
  - `column_group` for columns the rules left ungrouped, when the LLM picks one of the rule
    groups (`none` proposes nothing). Rule groups always win, and `ColumnGroupStage` leaves
    LLM-proposed groups to this stage.
- **People win.** A description a person wrote or approved is never overwritten; the object
  marker still records the new hash so the gate closes.
- **Failure-tolerant.** An unavailable LLM, a missing recording, a refusal, a truncated or
  invalid answer: the objects in that request save nothing and count as `enrich_failed`; the
  run still succeeds and the next run retries them (their hash was never recorded).
- Artifacts of dropped objects and columns are hidden. Run stats: `llm_calls`, `enriched`,
  `enrich_skipped`, `enrich_failed`, `enrich_missing`, `described_columns`, `llm_grouped`,
  `kept_reviewed`, `enrich_hidden`.
- **Tests.** T1 with a scripted `FakeLlmClient`, plus one replay test through the real factory
  (`tests/cassettes/enrichment`). The checked-in recording was hand-authored (its response
  model is `fake-llm`); `make record` replaces it with a live one, and the test asserts only
  what any good answer satisfies.

## Confidence and impact (P2.1)

The last stage of every run rescores each open artifact (not hidden, approved or rejected)
from its **current evidence** (`CatalogStore.latest_evidence`, one read per source) and the
**current join graph**. It writes a new version only when a score changes, keeps the
artifact's status and author, and says why in the revision's reason. Tiering (P2.2) reads
both scores.

**Confidence** (0 to 0.99; only a person makes something certain):

| Artifact | Supporting evidence combines as | Gate |
| --- | --- | --- |
| `column_group` | a sum of rule signals (name, type, key, profile) | — |
| `relationship` | noisy-OR (declared key, name rules, query-log joins) | value overlap |
| `description` | noisy-OR (the LLM's evidence) | — |

Value overlap under `INGEST_OVERLAP_MIN_RATIO` multiplies confidence by the overlap; at or above
it, it adds support at half its score. These are the formulas the stages already apply, so a
first run changes no confidence; the model is what P2.4's recalibration will tune.

**Impact** (how far a mistake would reach), from the joins inferred in P1.7 (hidden and
rejected joins excluded; "upstream of X" = objects with a chain of joins to X):

| Artifact | Impact |
| --- | --- |
| join `child -> parent.key` | joins sharing `parent.key` + objects upstream of the child |
| group or description of a join column `o.c` | 1 + joins on `o.c` + objects upstream of `o` |
| group or description of any other column | 1 |
| description of object `o` | 1 + objects upstream of `o` |

On the bronze/silver seed: the `fc_code` joins to `silver.sz_fc_master` score up to 92 (59 joins
at 50 or more); `sz_fc_master.fc_code`'s group scores 127; most column groups score 1. Run stats
count `rescored`.

## Trust tiers (P2.2)

The scoring stage also puts every open artifact in a tier, from its confidence and impact and the
thresholds in settings. This replaces approval at every step: people see only what needs them.

| Confidence | Impact < `INGEST_IMPACT_CUT` (50) | Impact >= the cut |
| --- | --- | --- |
| >= `INGEST_CONF_HIGH` (0.9) | `auto_accepted`: used | `review` |
| >= `INGEST_CONF_LOW` (0.6) | `provisional`: used, flagged | `review` |
| < `INGEST_CONF_LOW` | `hidden`: kept, not used | `review` |

- No evidence to score means `review`. The revision's reason says why, e.g.
  `tier: provisional (confidence 0.8 in [0.6, 0.9), impact 1 < 50)`.
- **People win.** Approved and rejected artifacts are never re-tiered or rescored.
- **Stable.** A stage that reaches the same conclusion keeps the artifact's tier (no new version);
  a changed conclusion starts over as `proposed` and is tiered again in the same run.
- **Stale is not a tier.** When a subject disappears or stops matching, its stage hides the
  artifact and marks its payload `"stale": true`; tiering ignores it. If the subject comes back,
  the fresh proposal has no flag and is tiered anew.
- LLM proposals carry evidence of 0.7, so on their own they are provisional.
- Run stats count each tier (`tier_auto_accepted`, `tier_provisional`, `tier_review`,
  `tier_hidden`). On the bronze/silver seed, before enrichment: 511 auto-accepted, 557
  provisional, 61 to review (the 59 high-impact `fc_code` joins and two hub key columns).

## Review queue (P2.3)

Everything tiered `review`, ranked by **priority = impact x (1 - confidence)** (unknown impact
counts as 1, no confidence as fully uncertain); ties go to the higher impact, then the subject.
On the bronze/silver seed the queue opens with the weakest joins into `sz_fc_master`
(`sz_employee.enterprise_fc_code`: confidence 0.75, impact 92, priority 23).

- **Bulk decisions.** `decide` approves or rejects many artifacts; each item names the version the
  reviewer saw. Outcomes: `decided`, `unchanged` (already so), `conflict` (it changed since:
  left alone), `not_found` (missing or stale). The reviewer becomes the author (`user:<id>`), the
  note the reason; evidence is kept.
- **Diff-only re-review.** If a stage re-proposes a decided artifact with a different conclusion,
  tiering sends it to `review` whatever its confidence (`re-review: changed since approved in
  vN`), and it stays there until a person decides. Its queue item carries the diff since that
  decision: changed payload fields (nested ones dotted), the confidence change, evidence kinds
  added and removed.
- **API** at `<prefix><ROUTE_REVIEW>` for data stewards, domain heads and admins: `GET /` (the
  ranked page), `GET /{artifact_id}` (evidence and diff), `POST /decisions`
  (`{decision, items: [{artifact_id, version}], note}`, at most 500 items).

## Spot checks and recalibration (P2.4)

**Spot checks.** Nobody looks at auto-accepted artifacts, so `INGEST_SPOTCHECK_RATE` (5%) of the
artifacts that would be auto-accepted go to `review` instead, with the reason
`spot-check: auto_accepted (confidence 0.95 >= 0.9, impact 1 < 50), sampled at 0.05`. The draw is a
SHA-256 of the artifact id and its payload: the same every run (no churn), fresh when the content
changes, uniform so the rate holds. Decided artifacts are never drawn again.

**Recalibration.** Every approve or reject is a label: the confidence at the decision and whether
a person agreed. From them, per source:

- `CONF_HIGH`: the lowest confidence at which the 95% Wilson lower bound of agreement, over all
  decisions at or above it, reaches `INGEST_TARGET_PRECISION` (0.95);
- `CONF_LOW`: the highest confidence (not above `CONF_HIGH`) below which the 95% Wilson upper
  bound of agreement stays within `INGEST_HIDE_PRECISION` (0.5);
- either side with fewer than `INGEST_RECALIBRATION_MIN_SAMPLES` (30) decisions keeps its value.

The report also gives how many spot checks were decided and how often people agreed. Thresholds
live in `.env`, so it recommends; a person applies it. `t2s.ingest.recalibrate` runs on
`INGEST_RECALIBRATION_CRON` (Mondays 03:00; empty = off) and stores each report as a `calibration`
artifact (scoring and tiering skip that kind). `GET <prefix><ROUTE_REVIEW>/calibration?source_id=`
returns a fresh report.
