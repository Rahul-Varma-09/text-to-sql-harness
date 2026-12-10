# harness.semantic

The in-house semantic store: the source of truth for entities, dimensions, metrics, join paths,
synonyms and each entity's owning domain. Validation against the catalog, Domain Head
certification (P2.7) and the Cube model generator (P2.13) build on it.

**Delivered in:** P2.5 (store, validation, API), P2.7 (certification, audit), P2.8 (cards), P2.9 (values), P2.13 (Cube model), P2.6 (metric drafting from query logs).

## Public interface

Other modules import only `harness.semantic` (names re-exported from `__init__.py`), never its
submodules. The model types and the `SemanticStore` port live in `harness.core` (QueryIR's
members are `entity.member`).

| Name | Purpose |
| --- | --- |
| `SemanticService(store, catalog, audit, clock)` | `model()`, `issues()`, `entity(name)`, `put_entity`, `delete_entity`, `put_vocabulary` (each with `actor`, `note`), `certify(entity, metric, certified=, actor=, domains=)`, `certify_many([(entity, metric), ...], certified=, actor=, domains=)` (all or none), `audit_trail(subject)`, `join_path(from, to)`: every change validated and audited |
| `CertificationDeniedError`, `definition(metric)` | Not the owning Domain Head (403); what a certification vouches for |
| `YamlSemanticStore(directory)` | The store as YAML files under `SEMANTIC_STORE_DIR` |
| `validate(model, catalog) -> list[Issue]`, `Issue`, `errors` | The model checked against what ingestion knows |
| `DraftingService`, `MetricDrafter`, `DraftBook`, `mine`, `MetricDraft`, `DraftRun`, `DraftStatus` | Metric drafting from query logs (P2.6, below); `SemanticService.check_entity(entity)` gives the errors a save would add, saving nothing |
| `SemanticValidationError` | A change that would add errors (its `issues`; 422 over HTTP) |
| `EntityNotFoundError`, `SemanticFileError` | Unknown entity; a store file that can't be read as what its place says |

## The model

An **entity** is one thing the business counts, on one table (`namespace.name`) of one source,
owned by a **domain**. **Dimensions** (`string`, `number`, `time`, `boolean`) slice and filter;
**metrics** aggregate (`count`, `count_distinct`, `sum`, `avg`, `min`, `max`), optionally
filtered by the entity's own dimensions; **joins** reach other entities on column pairs
(`keys`, not `on`: YAML 1.1 reads a bare `on:` as `true`). Synonyms sit on entities and members;
`vocabulary.yaml` maps business terms (`GMV`) to an entity or member. `join_path` is the shortest
chain of joins between two entities, walked in either direction.

## Validation

| Errors (block a change) | Warnings |
| --- | --- |
| unregistered source; unknown table or column; a type that doesn't fit (time on text, sum or avg over text, boolean on a non-flag); a metric filter on an unknown dimension; a join to an unknown entity or another source, on a missing column, between different type families, or one a reviewer rejected; a vocabulary term that resolves to nothing; a term or synonym that means two things | a join no inferred relationship supports |

A change is refused only for errors **it adds**; errors the model already had (a file edited by
hand, a table the source dropped) don't block unrelated changes, and `GET /issues` lists them.
Saving can't certify a metric: see Certification.

## Storage

```
semantic/model/                 (SEMANTIC_STORE_DIR)
  <source_id>/<entity>.yaml     one entity each
  vocabulary.yaml
```

Writes are atomic (temporary file, then rename) and leave defaults out. A file whose name or
folder doesn't match the entity inside it is refused with its path.

Reads parse with libyaml (`yaml.CSafeLoader`) and keep the parsed model until a file changes:
each read compares every file's size, mtime and inode, so the several reads a page view or a
certification makes cost a `stat` per file, not a parse of the whole model (about 0.35 s for
77 entities before). A file edited by hand is still picked up on the next read.

## API

At `<prefix><ROUTE_SEMANTIC>`: `GET /model`, `GET /issues`, `GET /entities/{name}`,
`GET /join-path?from=&to=` for analysts, data engineers, stewards, domain heads and admins;
`PUT /entities/{name}`, `DELETE /entities/{name}`, `PUT /vocabulary` for stewards, domain heads
and admins (422 with `issues` when a change adds errors; the warnings left otherwise).

## Certification and audit (P2.7)

- **Only the owning Domain Head certifies.** `certify` needs a Domain Head of the entity's
  `domain` (admins and stewards can't), and an entity that validates. Withdrawing works the
  same way.
- **Certification lasts while what it vouches for holds**: the metric's aggregation, column and
  filters, and its entity's source, table and domain. Cosmetic edits (description, synonyms,
  format) keep it; any of those changes lapses it (the save's audit entry lists `lapsed`
  metrics), and moving an entity to another domain lapses all of them: the new owner certifies.
  A save never grants certification.
- **Every change is audited** in the `AuditLog` port (Postgres table `audit_log`, append-only by
  trigger; migration `0003_audit`): `semantic.entity.put` / `.delete` (before and after, lapsed),
  `semantic.vocabulary.put` (before and after), `semantic.metric.certify` / `.decertify` (the
  definition and domain vouched for), each with the actor (`user:<id>`), time and note.
- **Hand edits can't certify.** A metric marked `certified: true` in the files without a
  certification on record for its current definition and domain is an error in `issues()`
  (`certification_not_on_record`).
- **Many at once.** `certify_many` takes metrics of any entities, all or none: if any is
  missing, outside the caller's domains, or (to certify) in an entity with errors, nothing
  changes. Each changed entity is written once, each changed metric gets its own audit entry
  with the one note, and metrics already so are left alone.
- **One audit read.** `issues()` checks every certified metric against the log with one
  `AuditLog.latest(subjects)` call (the newest entry per subject), not one query per metric.
- API: `POST /entities/{name}/metrics/{metric}/certification` `{certified, note}` (Domain Heads;
  403 for other domains); `POST /certifications` `{certified, note, metrics: [{entity, metric}]}`
  for a batch, answered with the metrics as they now are and followed by one index refresh; `GET /audit?subject=&limit=` (stewards, domain heads, admins); a
  `note` query parameter on `PUT`/`DELETE` goes into the audit entry.

## Metric drafting from query logs (P2.6)

The aggregates analysts keep computing by hand in the warehouse become draft metrics
(`harness/semantic/drafting.py`). **Drafts are never certified**: a person accepts one, and the
entity's Domain Head certifies it afterwards like any metric.

1. **Mine** (`mine`): the source's query log (`SourceAdapter.read_query_log`, last
   `SEMANTIC_DRAFT_LOOKBACK_DAYS`, at most `SEMANTIC_DRAFT_LOG_LIMIT` statements) parsed with
   sqlglot. A projection that is one plain aggregate over one column of an entity's table
   (`sum`, `avg`, `min`, `max`, `count(*)`, `count(DISTINCT x)`, `uniq`/`uniqExact`) is an
   observation; its `WHERE` conditions become metric filters when each is `=`, `!=`, `IN`,
   `NOT IN` or a comparison with literals on one of the entity's dimensions. Conditions on a
   time dimension are a window and are left out. Anything else (an expression, a subquery, a
   column no dimension covers, a condition on another table of a join) makes the meaning
   uncertain: the aggregate isn't counted (`unmapped`). `count(col)` (non-null count) and
   arithmetic over aggregates aren't read. Observations group by definition (entity,
   aggregation, column, filters); one some metric already has is `known`; one seen in fewer
   than `SEMANTIC_DRAFT_MIN_STATEMENTS` statements is `rare`. Each candidate keeps its
   statement and user counts, last seen, the aliases people gave it and one example
   statement (one line, cut to 600 characters, screened like any data value).
2. **Name** (`MetricDrafter`): the small model with the `metric-drafting` skill answers, in
   batches of `SEMANTIC_DRAFT_BATCH`, a name, description, synonyms and format per candidate,
   or `keep: false` with a reason. It never chooses what is computed. A name that isn't an
   identifier or is taken (by a member of the entity or another draft) is refused, and so is
   a metric whose entity wouldn't validate against the catalog with it
   (`SemanticService.check_entity`). An answer cut off at `SEMANTIC_DRAFT_MAX_TOKENS` is asked again in two halves (down to one candidate a call). Any other failed call drafts nothing; the next run asks again.
3. **Record** (`DraftBook`): events on `semantic:metric-drafts` (`metric_draft.drafted`,
   `.observed`, `.accepted`, `.dismissed`). A definition is drafted once (its id is a hash of
   the definition); later runs only refresh its counts, with no LLM call. At most
   `SEMANTIC_DRAFT_MAX_NEW` new drafts a run, most-used first; the rest wait (`deferred`).
4. **Decide**: `accept(id, actor, name=, note=)` adds the metric to its entity through
   `put_entity` (validated, audited as the person, `certified: false`), optionally renamed;
   `dismiss(id, actor, note=)` leaves it out for good, so the same aggregate is never drafted
   again. Either needs an open draft (409 otherwise).

API at `<prefix><ROUTE_SEMANTIC>`: `GET /drafts?status=open|accepted|dismissed` (readers);
`POST /drafts/run {source}` (editors; LLM spend attributed to the person on the
`metric_drafting` lane), `POST /drafts/{id}/accept {name?, note}`,
`POST /drafts/{id}/dismiss {note}` (editors). `SEMANTIC_DRAFT_SCHEDULE_CRON` runs
`t2s.semantic.draft` on the `ingest` queue for every registered source (empty = off). The
Semantic catalog page's **Drafts** tab shows them.

Tests: `tests/unit/semantic/test_drafting.py` (T1: mining rules, drafting, never certified,
decisions), `test_drafting_replay.py` (replayed small-model drafts), and the API in
`tests/unit/app/test_semantic_api.py`.

## Cards (P2.8)

Short texts in the vector store (`VectorStore` port; collection `cards`), so retrieval can go
from broad to narrow (P3.3). Built by `build_cards(model, tables)`, indexed by `CardIndex`, and
kept current by `CardService.refresh()`:

| Level | Kind | One per | Id |
| --- | --- | --- | --- |
| 1 | `domain` | domain, listing its entities and key measures | `domain:sales` |
| 2 | `entity` | semantic entity (description, synonyms, vocabulary terms, members) | `entity:orders` |
| 2 | `table` | live catalog table no entity covers yet (its ingested description) | `table:dw_ch.silver.sz_trip_scan_data` |
| 3 | `metric` / `dimension` | member: how it's computed, synonyms, vocabulary terms, certified | `metric:orders.gross_order_value` |

- Text spells identifiers out as words ("gross order value") for meaning and keeps them exact
  for keywords; members carry their entity's synonyms ("dark store" on `fc_count`).
- Metadata: `level`, `kind`, `ref`, `title`, `domain`, `source`, `certified`; searches filter on
  level, kind, domain and source.
- `rebuild` makes the collection match the cards exactly. A stored id is the card id plus a hash
  of its text and metadata (`metric:orders.revenue#3f2a…`), so only new or changed cards are
  embedded and ids no card has any more are deleted: a certification re-embeds about three cards
  (its metric's, and the entity and domain cards that count certified metrics), not all 2,000 of
  a 77-entity model. `plan(cards)` / `apply(plan, progress)` split it for progress reporting;
  search hits give the card id without the hash.
- The API refreshes the cards and the value index in the background after every semantic change,
  and the cards alone after a certification (it changes no value). One refresh runs at a time:
  changes made during a run share one more run after it (`app/refresh_gate.py`), so a burst of
  certifications on a large model starts two runs, not one each. `POST /index/rebuild` (stewards,
  domain heads, admins) starts a full rebuild in the background (202, e.g. after an ingestion
  run) and `GET /index/rebuild` reports where the latest run stands (`app/index_status.py`):
  state (`queued`, `running`, `done`, `failed`), stage, units done of the total, percent, and
  when finished what it rebuilt or why it failed. Everything to embed is worked out first
  (`CardService.refresh_all(progress)`, `ValueIndex.plan` then `apply`) and embedded in batches
  of `EMBED_BATCH` (`harness/knowledge/progress.py`), so the total is known before the first
  batch and the percent only goes up. Start-up's refresh goes through the same gate and shows on
  the same status; it and `POST /index/rebuild` keep cached answers, while a change drops them; `GET /cards/search?q=&level=&kind=&domain=&top_k=` searches
  (readers).
- With `VECTOR_ADAPTER=qdrant` the search is hybrid (dense + BM25, RRF). The recall test
  (`tests/integration/vector_qdrant/test_card_recall.py`) asks 22 business questions against
  the starter model plus 123 unmodelled seed tables: hybrid finds all 22 in the top 5 of their
  level, dense alone 19.

## Value index (P2.9)

`harness.knowledge.ValueIndex` (collection `values`) answers which column holds a value a
question names ("Pune", "COD"). It indexes string columns with at most
`INGEST_VALUE_MAX_DISTINCT` distinct values, from the profiles' `top_values` (so from the
profiling sample, with no extra source queries): one document per source, object, column and
value, its text the value alone, tied to the `entity.dimension` that reads the column
(`dimension_columns(model)`).

`GET /values/resolve?q=&entity=&source=&modelled_only=&top_k=` (readers) ranks matching
columns: exact whole-word mentions first, then columns of the given entities, then modelled
columns, then the value's share of the sample. On the seed, "Pune" is in dozens of columns;
about vehicles it resolves to `vehicles.city`, about shipments to `shipments.customer_city`.
Document ids carry a hash of their content, so a rebuild embeds only new or changed values
(1,598 values from 338 seed columns on the first build, none on the next).

## Cube model (P2.13)

`CubeModelWriter` compiles the semantic store into Cube Core YAML in `CUBE_MODEL_DIR`, one file
per entity, never edited by hand (gitignored; the API regenerates it). It runs when the API
starts and in the background after every semantic save, delete, vocabulary change and
certification, with `SEMANTIC_ENGINE=cube` (`native` turns it off). Changed files are replaced
atomically and files of entities no longer generated removed; Cube's `schemaVersion`
([../../semantic/cube_conf/cube.js](../../semantic/cube_conf/cube.js)) hashes the files, so a
running Cube recompiles on its next request.

The mapping follows the P2.12 spike's conditions ([spikes/cube/REPORT.md](../../spikes/cube/REPORT.md)):
`data_source: <source id>`; `SELECT * FROM <table> FINAL` for ClickHouse tables whose engine
keeps row versions (the catalog's `SourceObject.engine`); `toBool()` for booleans over integer
flags; the primary key and joined-on columns as (hidden) dimensions; metrics with their
filters, format and `meta.certified`; joins within a source; and an access policy per domain
for the groups `all_domains` and `domain_<domain>`. Entities that don't validate, whose table
isn't in the catalog, or whose source Cube doesn't serve are left out and logged.

Tests: the starter model's output is a snapshot (`tests/unit/semantic/snapshots/cube_model`,
`pytest --update-snapshots` to accept a change); `tests/integration/cube` has Cube (started by
`make infra-up`) serve the generated model on the seed.


**Dates stored as text.** The warehouse keeps many dates as text (`silver.sz_shipment.delivery_date` holds `2026-10-07`). A `time` dimension may read a text column: validation accepts it, and the generated cube parses it (`parseDateTimeBestEffortOrNull` on ClickHouse, a guarded cast on Postgres), so a value that isn't a date reads as empty. A time dimension on a number column is still an error.
