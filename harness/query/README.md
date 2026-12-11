# harness.query

Router and guards, hierarchical retrieval, QueryIR generation and validation, compilers, SQL validator, executor, composer, caches, and the L2 raw-SQL lane with repair.

**Delivered in:** P3, P5

## Public interface

Other modules import only `harness.query` (names re-exported from `__init__.py`), never its submodules.

- `parse_ir(data, model, *, max_rows) -> IRValidation`: JSON (an LLM's output) to a checked
  `QueryIR`. Shape errors come back as `BAD_SHAPE` issues, never as exceptions.
- `validate_ir(ir, model, *, max_rows) -> list[IRIssue]`: checks a `QueryIR` against the
  semantic model, errors first.
- `IRIssue(severity, code, path, member, message, suggestions)`: `path` points into the IR
  (`metrics[0]`, `filters[1].values[0]`, `time.dimension`, `limit`); `suggestions` are what
  was probably meant, so the generator can repair in one more turn.
- `InputGuard(max_chars).check(question) -> GuardResult`: the cleaned text and any `GuardHit`s.
- `Router(llm, guard, *, max_tokens, tracer).route(question, previous=, principal=,
  session_id=) -> RouteDecision`: the route, the cleaned question, a reason, and a
  clarifying question for `clarify`.
- `Retriever(cards, values, settings, *, tracer).retrieve(question, model, principal=,
  session_id=) -> Retrieval`: the entities, members, value hints and joins IR generation
  sees, and their compact `text`, within budget.
- `join_plan(model, entities)`, `directed_path(model, a, b)`, `reach(model, a)`: joins walked
  the way Cube walks them, from the many side to the one side.
- `IRGenerator(llm, skill, *, max_tokens, repair_max, max_rows, tracer).generate(retrieval,
  model, today=, previous=, principal=, session_id=) -> Generation`: the QueryIR for a
  question (`ok`), or why not (`cannot_answer`, `invalid`, `failed`).
- `Planner(source_engines, clock, *, max_rows, timezone).plan(ir, model) -> QueryPlan`;
  `resolve_period(period, today)`, `period_start(today, unit)`, `next_period(start, unit)`,
  `periods(start, end, unit)` (every period start in a range), `period_end(start, unit)`.
- `SqlValidator(source_roles, *, max_rows_scanned, tracer)`: `check(compiled, plan, model,
  principal) -> [SqlIssue]` (static checks and role policy, no I/O) and `validate(...,
  source) -> SqlValidation` (then EXPLAIN as the user). `check_statement(sql, dialect,
  allowed=, max_limit=)` and `allowed_tables(plan, model)` are the static parts.
- `Executor(compiler, *, top_n, max_bars, max_series, label_chars, tracer).run(plan,
  validation, principal) -> Execution(result, summary, chart)`; `SourcePool(sources,
  factory)` keeps one adapter per source (EXPLAIN); `summarise(plan, result, top_n=)` and
  `pick_chart(plan, result, summary, ...)` on their own.
- `Composer(llm, skill, *, max_tokens, repair_max, preview_rows, grouping, currency,
  tracer).compose(question, plan, model, execution, rows_scanned=) -> Answer`;
  `build_fact_sheet(...)`, `unsupported(texts, sheet)` (the output guard) and the number
  helpers `extract`, `supported`, `format_value`.
- `DeltaGenerator(llm, skill, *, max_tokens, repair_max, max_rows, tracer).generate(follow_up,
  base_question, base_ir, retrieval, model, today=) -> FollowUp`: an L0 follow-up as a
  change to the previous query (P3.9).
- `ResultCache(store, clock, *, ttl_s, tracer)` and `SemanticCache(store, clock, *, ttl_s,
  answer_style, tracer)`: `get(..., max_age_s=)` / `put(...)` / invalidation;
  `semantic_version(model)` (P3.10).
- L2 (P5.1): `build_schema(retrieval, model, catalog, *, engines, max_tables, max_columns)
  -> SqlSchema | None` (the pruned schema); `SqlGenerator(llm, skills_by_engine, *,
  max_tokens, max_rows, tracer).generate(question, schema, today=) -> SqlGeneration`;
  `SqlLane(generator, catalog, *, engines, max_tables, max_columns, max_rows, timeout_s)`
  for the pipeline. `SqlValidator.check_scope` / `validate_scope` take a `SqlScope` instead of
  a plan (`scope_of(plan, model)` is L1's); `Executor.run_sql(source, compiled, validation,
  principal, max_rows=, timeout_s=)`, `describe_rows(result)`; `Composer.compose_rows(...)`,
  `build_rows_fact_sheet(...)`; `ResultCache.statement_key` / `get_key` / `put_key`;
  `sql_fields(result)`. Repair (P5.2): `fix_sql(sql, engine, *, tables, max_limit) -> SqlFix`,
  `repairable(issues)`, `sql_repair_prompt(sql, issues)`; `SqlLane.write(question, schema, *,
  today, check) -> SqlWritten` runs the loop.
- `AskPipeline(...)`: `session(principal, session_id)` and `ask(question, state, principal,
  max_age_s=) -> AsyncIterator[AskEvent]`: the whole query plane as a stream (P3.11).
  `Container.ask` builds it from the app's components.

## Input guard and router (P3.2)

Every question passes the **input guard** first. It needs no model:

- Cleans the text: NFKC (folds full-width and look-alike letters), removes control and
  invisible characters (zero-width, bidi overrides), collapses spaces and blank lines.
- Refuses `empty`, `too_long` (`QUERY_MAX_QUESTION_CHARS`), `injection` (overriding or
  revealing instructions, new personas, role markers and chat templates, jailbreak phrases,
  bypassing security) and `write_sql` (SQL statements that change data or the server).
- Patterns are narrow on purpose: business wording such as "users who skip onboarding
  messages", "items deleted from cart" or "grant amount by region" passes.

Then the **router** makes one small-model call (`purpose="router"`,
`QUERY_ROUTER_MAX_TOKENS`) and picks a route:

| Route | Meaning | Built in |
|---|---|---|
| `L0` | follow-up that changes the previous answer; delta merged onto the previous query | P3.9 |
| `L1` | new question about measures; retrieval then QueryIR | P3.3–P3.8 |
| `L2` | needs raw rows or logic beyond the semantic layer | P5.1 |
| `L3` | why / what-if; several steps of analysis | P9.4 |
| `clarify` | too vague; `clarification` holds one question back | |
| `out_of_scope` | not about the data, or asks to change data | |
| `refused` | the guard or the model flagged it; never chosen by the model as a route | |

- The model also returns `injection`; true refuses with a `GuardHit(source="model")`.
- `L0` without a previous turn becomes `L1`.
- A failed call (error, bad JSON, cut off) sends the question to `L1` with
  `fallback=True`: the governed path, where the IR and SQL validators still apply.
- One span `query.router` with `t2s.lane`, `t2s.router.fallback` and `t2s.guard.codes`.
- Replay cases live in `testkit/routing.py`; `make record` refreshes their recordings.

## Hierarchical retrieval (P3.3)

`Retriever.retrieve` goes from broad to narrow over the cards (P2.8):

1. **Domains:** the top `RETRIEVAL_TOP_DOMAINS` domain cards.
2. **Entities and members:** `RETRIEVAL_TOP_K` hits each, across the whole model and within
   each top domain, so a wrong domain doesn't lose an entity. Ranks are combined by
   reciprocal rank fusion (scores differ between adapters and levels). A member hit counts
   for its entity too.
3. **Named outright** (`mentioned`): vocabulary terms, synonyms and member or entity names the
   question contains as whole words, in any case or naming style ("GMV", "payment method",
   "dark stores"), count as top hits. This keeps recall when vector search ranks a short
   term low. A member's name only ranks the member: it votes for its entity, like a search's
   top hit, only when few entities share the name (`NAMED_MEMBER_MAX_OWNERS`) and it is a
   metric ("revenue") or a dimension of more than one word ("payment method"). A one-word or
   shared dimension ("city" is on 14 entities in the dev warehouse, "time", "month") says
   nothing about which entity; it used to name every owner, and with all of them shown first
   the entity search had ranked top was cut (the question-set run of 11 Dec 2026).
4. **Values:** exact value mentions from the value index (P2.9), modelled dimensions only
   ("Pune" is a `vehicles.city`).
5. **Entities kept:** an entity the question names (its name, a synonym, or a vocabulary
   term: "FC" is `fulfilment_centres`) always, plus at least one searched entity, ahead of
   searched ones, which collect a vote per
   search scope and used to outrank it; then the best up to `RETRIEVAL_MAX_ENTITIES`, plus
   a **bridge** when neither of
   the top two reaches the other (revenue by vehicle type: `shipments` reaches `orders`, and
   `vehicles` through `trips`).

The compact rendering, one line each:

```
Domains: sales, operations
## orders (domain sales) One row per customer order.
- orders.gross_order_value [metric: sum(order_value), currency] Order value before discounts. Also: GMV.
- orders.order_date [dimension: time]
Values named in the question:
- "Pune" is a vehicles.city
Joins (from the many side to the one side):
- shipments -> orders on shipments.order_id = orders.order_id
A question over all of these is asked from: shipments
Not in the semantic layer: dw_ch.silver.sz_employee
```

Members are listed as searched hits first, then the rest of each shown entity's members
(certified metrics, other metrics, time dimensions, the rest). When they don't all fit the
member budget, every shown entity's row count goes first, then the searched hits, then the
entities take turns tier by tier (time dimensions, join-key dimensions, certified metrics,
other metrics, the rest), so a large entity can't crowd out a later one (with a 77-entity
model, `shipments`' 160 members used to leave `trips` without `trip_count`, and
`fc_scorecards`' 135 certified metrics left it no date for "last month" and no `fccode`
for "by FC").

The cards are searched without relative periods ("last month", "this quarter", "past 30
days", `search_text`): their words matched members named after them (`last_month`,
`last_date`), which then outranked the entity the question is about. The question itself
still reaches the model whole.

When no shown entity reaches all the others, a further line names the ones that combine:
`Fewer of them are asked from: shipments (with trips)`. Without it the model read "asked
from: none" as "these never combine" and dropped half of "trips and shipments delivered".

**Budgets:**
- Each stage has a budget (`RETRIEVAL_BUDGET_DOMAINS`, `_ENTITIES`, `_MEMBERS`, `_VALUES`,
  `_JOINS`), and settings refuse stage budgets that add up to more than
  `RETRIEVAL_TOKEN_BUDGET`.
- Tokens are estimated per line (`RETRIEVAL_CHARS_PER_TOKEN`, rounded up, newline included),
  so the sum is an upper bound for the whole text.
- Items are added best first; one that doesn't fit is left out and counted in `dropped`. An
  entity whose description doesn't fit is shown without it.
- `Retrieval.tokens` reports usage per stage.

**Tracing:** spans `query.retrieval.domains`, `.cards`, `.values` and `.render`.

**Tests:**
- T1 (`tests/unit/query/test_retrieval.py`): 17 business questions on the in-memory store;
  Hypothesis over budgets and questions checks that no budget is ever exceeded.
- T3 (`tests/integration/vector_qdrant/test_retrieval_recall.py`): 18 questions on real
  Qdrant hybrid search, with all 123 unmodelled seed tables competing; every needed member
  is retrieved.

## IR generation (P3.4)

One small-model call (`purpose="ir_generation"`, `QUERY_IR_MAX_TOKENS`):
- **System prompt:** the pinned `query-ir-generation` skill
  ([skills/query-ir-generation/SKILL.md](../../skills/query-ir-generation/SKILL.md)). It
  holds the rules for metrics and dimensions, time windows (relative and absolute),
  filters by type, joins, top N, and examples.
- **User message:** today's date, the row limit, the question (and the previous question
  if any) and the retrieval's compact text.

**Structured output:** the answer is `{"status": "ok" | "cannot_answer", "reason", "query"}`.
`response_schema()` derives its JSON schema from QueryIR and reduces it to what structured
outputs accept:
- Unsupported keywords are dropped: patterns, numeric and length bounds, defaults, titles,
  the discriminator.
- `oneOf` becomes `anyOf`.
- Every object is closed (`additionalProperties: false`) and lists all its fields as
  required.
- What the schema can't say, `parse_ir` checks afterwards.

**Repair:**
- `parse_ir` and `validate_ir` check the query.
- On errors, the model's answer and a list of the issues (path, message, suggestions) go
  back as another turn, up to `QUERY_REPAIR_MAX` times; then the status is `invalid` with
  the last errors.
- Warnings (uncertified metrics) don't trigger a repair; they come back with the `ok`
  result.
- A failed call (error, bad JSON, cut off) is `failed`, without a repair turn.

**Tracing:** span `query.ir_generation` with `t2s.ir.status`, `t2s.ir.attempts` and
`t2s.skill` (`name@version`). `Generation.skill_hash` is the SKILL.md content hash.

**Tests:**
- `tests/unit/query/test_generate.py`: the scripted model, repair turns, every failure
  path.
- Schema checks: the schema uses only allowed keywords, and every valid QueryIR fits it
  (Hypothesis with `jsonschema`).
- `tests/unit/query/test_generate_replay.py`: replayed cases from `testkit/generation.py`.

## Planner and compilers (P3.5)

`Planner.plan(ir, model)` makes a `QueryPlan` (port in `harness.core`), so a compiler needs
neither the semantic model nor the date:
- **Members:** each member's kind, type and domain.
- **Source:** the one source and its dialect (`SOURCE__<ID>__ADAPTER`).
- **Dates:** `today` in `QUERY_TIMEZONE`, and the time window's period as inclusive dates.
  - *Not current:* `count` whole units before the current one ("last month" is November
    1–30 on 2 December).
  - *`include_current`:* the current unit so far, plus `count - 1` before it ("this
    quarter" is 1 October to today).
  - Weeks start on Monday.
- **Limits:** `limit` is the IR's limit (capped at `QUERY_MAX_ROWS`) or the cap. When the IR
  set none, `fetch_limit` is one more, so a cut shows as `truncated`.

The compiler is chosen by `SEMANTIC_ENGINE` through the `t2s.compilers` entry point
(`app/compilers.py`):
- `cube` is the `adapter_compiler_cube` package
  ([README](../../adapters/compiler_cube/README.md)).
- Without `CUBE_API_URL` there is no compiler and the API still starts.
- At startup, the app warms the compiler for every source role (spike condition C6).

**Cube query mapping:**
- **Filters:** a time window becomes `timeDimensions` with a `dateRange`. Filters map by
  member type, and filters on metrics become HAVING conditions.
- **Order:** the IR's `order_by`; otherwise a trend runs oldest first, and anything else
  gets Cube's default (first measure, descending).
- **Limit and timezone:** `fetch_limit` and `QUERY_TIMEZONE`.

`compile` returns Cube's SQL with its parameters inlined, so P3.6 validates and EXPLAINs the
statement that runs. The T3 test runs that SQL on ClickHouse under the same role and gets
Cube's rows back, for four plans that cover filters, HAVING, time buckets and two-step joins.

## SQL validator (P3.6)

The last check before a compiled statement runs. Its rules are code, like the input
guard's, not settings. The statement is parsed with sqlglot in the source's dialect.

| Code | Refused when |
|---|---|
| `parse` | the SQL doesn't parse (also `INTO OUTFILE`, `KILL QUERY`) |
| `multiple_statements` | more than one statement |
| `not_a_select` | anything but a single SELECT (with or without WITH): DDL, DML, `SYSTEM`, `SET`, `SHOW`, `GRANT`, UNION |
| `clause` | `SETTINGS` (could lift the server's limits) or `FORMAT` |
| `table_not_allowed` | a table outside the plan's allow-list: the tables of the entities its members belong to and its joins pass through, as `db.table` (CTE names excepted) |
| `table_function` | `url()`, `remote()`, `file()`, `numbers()`... anywhere |
| `function_not_allowed` | `sleep`/`sleepEachRow`, `dictGet*` (dictionaries skip row policies), `getSetting`, and functions that reach files, URLs or other servers |
| `no_limit` / `limit_too_high` | the outermost SELECT has no literal LIMIT, or one above the plan's `fetch_limit` |
| `engine` | compiled for another dialect than the source's |
| `no_role` / `role_not_allowed` | the user has no database role, or not the one the source runs as (`SOURCE__<ID>__ROLE`) |
| `too_costly` | EXPLAIN (as the user) estimates more rows read than `QUERY_MAX_ROWS_SCANNED` |
| `explain_failed` | the source couldn't EXPLAIN it (the reason is logged, not returned) |

**Order of checks:** static checks first, then the role policy. EXPLAIN runs only when both
pass. An engine that can't estimate a cost (`rows_scanned` None) is let through.

**Tracing:** span `query.sql_validation` with `t2s.sql.ok`, `t2s.sql.issues` and
`t2s.sql.rows_scanned`.

**Tests:**
- Fixtures: `tests/unit/query/fixtures/sql_checks.yaml` holds Cube's real SQL that must pass
  and 36 forbidden statements, each with its expected code; add attack cases there (P10.6).
- T3: `tests/integration/cube/test_explain_limits.py` runs EXPLAIN on Cube's SQL against the
  seed, at the limit and one row under it.

## Executor, summary and chart (P3.7)

**Whose role runs the query.** `Executor.run` refuses a plan whose validation didn't pass
(`NotValidatedError`), then runs it through the compiler as the user's database role. With
Cube, each role is its own database user (`CUBE_ROLE_PASSWORD__<role>`), so the source's
grants and row policies apply to the user. Cube generates the same SQL for the same plan and
user as the validated statement, and the T3 tests run both.
- Users may query a source as its own `SOURCE__<ID>__ROLE`, or as any role in
  `SOURCE__<ID>__QUERY_ROLES`. The validator's role policy refuses any other role.
- EXPLAIN runs as the source's own role: an estimate from table metadata, the same whoever
  asks.

**Summary** (`summarise`): facts only; the composer (P3.8) phrases them and checks every
number against them.
- Rows, truncation, the grouping columns, and how many rows have an empty group (`None`,
  e.g. shipments without a trip).
- Per metric:
  - how many values, the minimum, maximum and mean;
  - for **additive** metrics only (sum, count), the total and each named group's share of
    it. An average or a distinct count doesn't add up across groups.
  - the `QUERY_SUMMARY_TOP_N` highest and lowest groups;
  - over time, the change from the first to the last period, summed per period for
    additive metrics. It is omitted when several non-additive values share a period. The
    last period is marked `last_partial` when the window reaches today.

**Chart** (`pick_chart` → `ChartSpec`): `type`, `x`, `y`, `series`, `stacked`,
`horizontal`, plus a `reason`. The web app draws it with Chart.js.

| Shape | Chart |
|---|---|
| one row, no groups | `kpi` |
| a time bucket, alone or with one dimension of ≤ `QUERY_CHART_MAX_SERIES` values and one metric | `line` (series by the dimension) |
| one dimension, ≤ `QUERY_CHART_MAX_BARS` values | `bar`, horizontal past `QUERY_CHART_LABEL_CHARS` |
| two dimensions and one metric, the second within the series limit | `bar` with series, stacked only when the metric adds up |
| no rows, metrics of different formats (money next to counts), anything else | `table` |

**Tracing:** spans `query.execute` (rows, truncated, elapsed) and `query.summarise` (chart
type).

**Tests:**
- `tests/unit/query/test_summary_and_chart.py`: the maths and the chart choice.
- `tests/integration/cube/test_row_policies.py`: the seed's `harness_pune` role has a
  ClickHouse row policy showing only Pune's vehicles, so the same question returns only Pune
  for it.

## Composer and output guard (P3.8)

The written answer. Every number in it is either taken from the data by code, or written by
the model and checked against the data.

**The answer** (`Answer`):

| Part | From | Contents |
|---|---|---|
| `headline` | model | the direct answer, with its key number and period |
| Key findings | model | totals, leaders and laggards with shares, spread, each further metric, change over time, gaps |
| Breakdown | model | the groups compared, two metrics connected (volume vs order size) |
| Trend | model | first to last period, direction, size, shape; an unfinished last period said plainly |
| How this was calculated | code | each metric's definition and aggregation, grouping, filters, dates and time zone, sorting, rows returned and read, certification |
| Caveats | code | a cut result, the current period in progress, rows with no group, uncertified metrics, no rows |
| `follow_ups` | model | up to three next questions |
| `chart` | P3.7 | the chart spec |

**The model's input and instructions:**
- *Instructions:* the pinned `answer-composition` skill
  ([skills/answer-composition/SKILL.md](../../skills/answer-composition/SKILL.md)). It asks for
  a detailed answer that covers every aspect, with its rules and a worked example.
- *Input:* a **fact sheet**: what was measured and how, the period with exact dates, the
  filters, every summary fact with its numbers already formatted, and up to
  `QUERY_COMPOSE_PREVIEW_ROWS` result rows. The model returns `{headline, key_findings,
  breakdown, trend, follow_ups}` as structured output.

**Numbers:**
- Money and counts use `QUERY_NUMBER_GROUPING`: international (1,234,567) or Indian
  (12,34,567).
- Money takes `QUERY_CURRENCY_SYMBOL` and 2 decimals; shares and percentages take 1 decimal.
- Dates read `1 Nov 2026`; periods read `Nov 2026`, `Q4 2026`, `week of 2 Nov 2026`.

**The output guard** (`unsupported`) reads every number back out of the model's text:
- *What it reads:* digit grouping, ₹/$/€/£, %, "per cent", "percentage points", scale words
  (k, lakh, crore, M, bn), signs including −, and ISO dates.
- *What it ignores:* digits inside identifiers such as `fc_code2`.
- *How a number is accepted:* it must be a fact, rounded no further than written ("₹12.3
  lakh" and "56%" stand for ₹12,34,567.89 and 55.7%; "₹12.4 lakh" and "50%" do not).
  Percentages match only percentages and plain numbers only plain numbers, so "3%" is never
  a count of 3.
- *What it refuses:* computed sums, differences and ratios, because they are in no fact.

**When the guard refuses:** the model gets the list of refused numbers in one more turn
(`QUERY_COMPOSE_REPAIR_MAX`). If that still fails, or the call fails, the headline and
findings are written from the facts by a template, which always passes the guard (a tested
property), and `fallback` is set. An empty result needs no model call. `rejected` keeps every
refused number for review.

**Known limit:** the guard proves every number is in the facts, not which group it belongs
to. A real figure attached to the wrong group (Pune's average given to Nagpur) passes; the
skill forbids it, and a test pins the behaviour.

**Tracing:** span `query.compose` with `t2s.answer.fallback`, `.attempts` and `.rejected`.

**Tests:**
- `test_numbers.py`: formatting, reading and tolerance, including a property test.
- `test_compose.py`: ten unfaithful narratives rejected, a faithful one accepted, the
  skill's own example accepted, repair, fallback, the empty result, the template answer always
  passing, and the fact sheets as snapshots.
- `test_compose_replay.py`: replayed answers.

## Follow-ups, the L0 lane (P3.9)

`DeltaGenerator` makes one small-model call (`purpose="ir_delta"`, `QUERY_DELTA_MAX_TOKENS`)
following the pinned `query-ir-delta` skill
([skills/query-ir-delta/SKILL.md](../../skills/query-ir-delta/SKILL.md)).
- *Input:* the previous question and query (the working set's base, from `harness.memory`),
  the follow-up, and retrieval run on the follow-up, for members it names that the previous
  query didn't use.
- *Output:* `{status: ok | new_question | cannot_answer, reason, delta}`.
- *Checks:* the delta is merged (`harness.memory.merge`) and the result checked with
  `validate_ir`. A merge error or validation errors go back as repair turns
  (`QUERY_REPAIR_MAX`): an unknown member with its suggestion, or a breakdown no entity can
  join.
- *Not a change:* `new_question` means the follow-up doesn't build on the previous query;
  answer it as L1.
- *Statuses:* `ok` (with `ir`, `delta` and `changes`), `new_question`, `cannot_answer`,
  `invalid` (still failing after every repair), `failed`.
- *Tracing:* span `query.ir_delta`.

## Caches (P3.10)

Both caches sit on the `CacheStore` port: Redis when `MEMORY_CACHE_URL` is set (shared by
every API worker, keys under `CACHE_KEY_PREFIX`), otherwise in memory per process.

| | Result cache | Semantic cache |
|---|---|---|
| Stores | the rows of one validated statement | a whole answer: rows, summary, chart, written answer |
| Key | source, dialect, **database role**, exact statement, row limit | resolved plan (without `today`), semantic model version, role and domains, answer style |
| Saves | running the query | compiling, validating, EXPLAIN, running and composing |
| Shared by | every plan compiling to the same SQL, for that role | every phrasing resolving to the same plan, for that scope |
| Cleared by | TTL; `invalidate_source(source_id)` | TTL; any semantic change (`Container.semantic_changed`); a new model version, skill or number style changes the key |

**Freshness:**
- Entries expire after `CACHE_TTL_S`.
- A request may ask for fresher data with `max_age_s` (0 skips the cache); an older entry is
  a miss.
- Hits report `fetched_at` and `age_s`: the age of the **data**. An answer composed from a
  result-cache hit keeps that result's fetch time.

**Why each part of the keys:**
- *The role,* because row policies give roles different rows for the same SQL.
- *The resolved dates and not "today",* so "last month" asked on 2 and on 15 Dec is one entry
  and on 5 Jan another.
- *The model version,* so a certification or an edited metric never serves an answer built
  on the old definition.

**What's not stored, and what's discarded:** template fallback answers (P3.8), so a later ask
can do better. An entry that can't be read back (written by an older harness) is a miss and
is removed.

**Tracing:** spans `query.result_cache` and `query.semantic_cache` with `t2s.cache.hit`,
`t2s.cache.age_s` or `t2s.cache.miss` (not cached / older than asked for / fresh data asked
for).

**Tests:**
- `tests/unit/query/test_cache.py`: hit, miss and staleness for both caches; expiry to the
  second; scope, version and style separation; spans.
- `CacheStoreContract`: on the fake (T2) and on Redis (T3, `tests/integration/cache_redis`,
  with real expiry).

## Ask: the query plane end to end (P3.11)

`AskPipeline.ask` runs one question through every stage and yields typed events. The app
streams them at `POST {ROUTE_ASK}` as server-sent events.

```
guard + router -> retrieval -> IR (L1) | follow-up delta (L0, falls back to L1 on "new question")
  -> planner -> semantic cache? -> compile -> validate (EXPLAIN) -> result cache? -> execute
  -> compose -> both caches -> done
```

| Event | When | Carries |
|---|---|---|
| `session` | first | `session_id`, `turn`, `resumed` |
| `status` | before each stage | `stage` (route, retrieve, query, plan, compile, validate, execute, compose), a message to show |
| `lane` | after routing (again if a follow-up turns out to be new) | `route`, `reason`, `clarification` |
| `query` | the query is settled | `ir`, `via` (`generated`/`merged`), `changes` |
| `cache` | on a hit | `kind` (`semantic`/`result`), `fetched_at`, `age_s` |
| `result` | rows are ready | `columns`, `rows`, `truncated`, `chart` |
| `answer` | the answer is written | the `Answer` (P3.8) |
| `agent_step` | L3, as the investigating agent works (P9.9) | `task_id`, `kind` (`started` with `max_steps`; `plan`, `delegated`, `stopped` with `text`; `tool` with `tool` and `decision`) |
| `investigation` | L3, the investigation finished (P9.4) | `task_id`, `steps`, `partial`, `stopped`, `tools`, tokens, `failed_tools` |
| `error` | a stage stopped the turn | `stage`, `code`, a message safe to show |
| `done` | always last | `outcome`, `session_id`, `turn`, `elapsed_ms`, `message` |

**Outcomes:**
- `answered`.
- `clarify` (the router's question back), `out_of_scope`, `refused` (input guard or model).
- `not_available`: L2 or L3 turned off (`QUERY_L2_ENABLED`, `AGENT_L3_ENABLED`), or L2 on a
  source engine with no `sql-fallback-<engine>` skill pinned.
- `cannot_answer` (no member fits).
- `failed`, with an `error` event first.

**Error codes:** `access_denied`, `too_slow`, `unavailable`, `conflict` (the conversation
changed in another tab), `refused:<validator codes>`, `failed`. Messages never carry an
exception's text, a host or SQL; those go to the log and the trace.

**Memory:** every step is a memory event (P3.9).
- A turn with rows, or a clarify/refuse/out-of-scope reply, is *answered*; anything else is
  *failed* with its stage, and never becomes the base for follow-ups.
- A turn left open (the browser closed the stream) is closed as `abandoned` when the next
  question arrives.

**Caches** (P3.10):
- A semantic hit skips compiling through composing.
- Without one, the statement is still compiled and validated, then rows come from the result
  cache when fresh enough.
- `max_age_s` asks for fresher data; 0 means fresh.
- Answers built on cached rows keep the rows' `fetched_at`.

**Tracing:** span `query.ask` around everything, with `t2s.ask.outcome` and the lane; each
stage keeps its own span.

**Tests:**
- `tests/unit/app/test_ask_api.py`: the event sequence for every outcome, cache hits of both
  kinds, a follow-up, memory's record of each turn, and the HTTP errors before the stream
  starts, all through the endpoint with fakes.
- `tests/integration/cube/test_ask_end_to_end.py` (T3): the same endpoint with real Cube,
  EXPLAIN on ClickHouse, execution as the user's role and both caches in Redis. Only the
  model calls are scripted. The answer's rows equal ClickHouse's own counts, a second ask is
  a semantic-cache hit, and the Pune-only role gets its own rows, never the cached ones.

The app regenerates the Cube model from its catalog at startup, so an app whose catalog is
empty (a fresh in-memory store) generates, and leaves, no cubes. Ingest the source first.

## The L2 lane: SQL written for the question (P5.1)

Questions the semantic layer can't express (individual records, ranking inside groups,
running totals, one row against another) route to L2. With `QUERY_L2_ENABLED=true`:

```
retrieval -> pruned schema -> SQL generation (frontier, sql-fallback-<engine>)
  -> code fixes -> validate (the same checks, scoped to the schema)
     -> refused? findings back to the model (at most QUERY_REPAIR_MAX turns) -> code fixes -> ...
  -> result cache? -> run as the user -> compose (the same output guard) -> done
```

**The pruned schema** (`build_schema`) is what retrieval found, as tables on one source (the
best entity's):
- the tables of the retrieved entities, best first, then catalog tables no entity models;
- at most `QUERY_L2_SCHEMA_MAX_TABLES` tables and `QUERY_L2_SCHEMA_MAX_COLUMNS` columns each;
- columns, types and storage engines from the catalog; descriptions from the semantic model;
- the columns the model names first, and every join key always;
- joins only from the semantic model, between tables shown.

No table on a configured source: the turn ends `cannot_answer` before any model call.

**Generation** (`SqlGenerator`) is one frontier call following the source engine's pinned
`sql-fallback-<engine>` skill (`skills/sql-fallback-clickhouse`). It answers JSON
`{status, reason, sql}`:
- `cannot_answer`: the turn ends `cannot_answer` with the model's reason.
- No skill for the engine: `not_available`.
- A failed or empty answer: `failed` at the query stage.

**Repair** (P5.2) is done by `SqlLane.write`.

Code fixes come first (`harness/query/sqlrepair.py`, `fix_sql`). Each is a sqlglot rewrite:
- `final`: ClickHouse tables whose engine collapses rows get `FINAL`. The validator can't see
  this mistake, so it is applied to every statement, not only refused ones.
- `qualify`: a bare or wrongly cased table name gets the schema's `db.table`, when exactly one
  shown table has that name.
- `limit`: a missing LIMIT is added; one above the row limit is lowered to it.
- `clauses`: `SETTINGS` and `FORMAT` are dropped.

What the validator still refuses goes back to the model as the next turn of the same
conversation: its own answer, the refused SQL, and each finding.
- EXPLAIN's database error rides along as the issue's `detail`, which is never shown to users.
- At most `QUERY_REPAIR_MAX` more turns.
- Role and engine issues are never repaired.
- The model may give up with `cannot_answer`.

*How this was calculated* says which fixes applied and how many turns the repair took. Errors
at execution time are not repaired.

**Validation** is the same `SqlValidator` as L1, with a `SqlScope`:
- the tables it may read are the schema's;
- the LIMIT may be at most `QUERY_MAX_ROWS`;
- then the role policy, the engine, and EXPLAIN as the user against `QUERY_MAX_ROWS_SCANNED`.

A refusal is `error` `refused:<codes>`; memory records the codes and the SQL.

**Execution** runs the statement on the source adapter itself (no compiler), as the user's
database role, capped at `QUERY_MAX_ROWS` rows and `QUERY_L2_TIMEOUT_S`. The result cache keys
it by source, statement, role and row limit.

**The answer** goes through the same composer, skill and output guard.
- The fact sheet has no plan. It states the row count, each numeric column's range, and a
  preview of the rows.
- *How this was calculated* names the skill and the tables read.
- A caveat says the answer is SQL written for this question, not certified metrics.
- The `result` event carries the SQL as `query`, a table chart, and fields (a numeric column
  that isn't a key is a metric).

**Evals:** the golden runs turn L2 off (its cases expect `not_available` until Phase 5 adds
the per-engine section).

**Tests:**
- `tests/unit/query/test_sqlgen.py`: the schema, the generator, the scope, `run_sql`, and the
  rows fact sheet.
- `tests/unit/query/test_sqlrepair.py` (the P5.2 gate): every known-broken query in
  `fixtures/sql_repairs.yaml` is fixed in code with no model turn, and passes the validator.
  It also covers what code leaves to the model, the repair turns and their limit, the
  database error in the prompt, and that role issues get no repair turn.
- `tests/unit/query/test_sqlgen_replay.py` (T1, replayed): the frontier answer for each
  `testkit/sqlgen.py` case reads the right tables with the question's LIMIT and passes the
  validator. One case takes a repair turn and a code fix.
  - The recordings in `tests/cassettes/sql_generation` are hand-written until `make record`
    replaces them.
- `tests/unit/app/test_ask_l2.py`: the endpoint's L2 events, the cache, and every stop.

## What validate_ir checks (P3.1)

| Code | When |
|---|---|
| `unknown_member` | the member is not in the model; suggests synonyms, vocabulary terms, then close spellings |
| `not_a_metric` / `not_a_dimension` / `not_a_time_dimension` | a member in the wrong place |
| `operator_type` | the operator does not fit the member's type (`gt` on text, `contains` on a number) |
| `value_type` | a filter value does not fit (text for a number, `"yesterday"` for a date) |
| `cross_source` | members from more than one source |
| `not_joinable` | no referenced entity reaches all the others through joins in their declared direction (Cube's rule); names the entities that would |
| `limit_too_high` | `limit` above `QUERY_MAX_ROWS` |
| `uncertified_metric` | warning only: the metric is not certified yet |

Metrics with no dimensions are separate totals and never need a join.

## Bridged queries

A query whose entities don't reach each other (orders by FC: `orders` has no FC, and
nothing joins orders to `fulfilment_centres`) is asked from a **bridge**, the model's entity
that reaches them all (`shipments` joins both; `joins.bridge`, fewest entities reached,
then name, the same pick retrieval shows). `validate_ir` accepts it, the planner records
`QueryPlan.bridge` and `join_paths`, and the Cube compiler sends them as `joinHints`:
without them Cube answers "Can't find join path". Cube counts the one side once per group
(`COUNT(DISTINCT order_id)`, sums over distinct keys), and the answer's "How this was
calculated" says what it was joined through: rows with no bridge record (orders never
shipped) are left out, and a row linked to several groups counts in each. Only when no
entity reaches them all is the query refused (`not_joinable`).

The same holds without a bridge when a metric is grouped by an entity it doesn't reach
(orders by `shipments.fc_code`): the planner lists its entity in `QueryPlan.repeated`, the
summary gives it no total or shares (the groups overlap: an order shipped from two FCs is
in both), and the answer carries the "Joined through" line.
