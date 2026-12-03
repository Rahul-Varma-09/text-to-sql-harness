# P2.12 Cube spike: report

**Question.** Can Cube Core be the harness's semantic engine on ClickHouse (the decision
recorded in the plan), answering correctly, without double counting, under each user's own
access rights, fast enough, and with SQL the validator can EXPLAIN?

**Answer: adopt Cube Core, on six conditions** (below). All 48 checks pass on the seed once
they are met. Without them, Cube returns wrong numbers in three ways and leaks a database user
in one, so the conditions belong in the P2.13 generator and the P3.5 `CubeCompiler`, not in
anyone's memory.

Setup: Cube Core **v1.8.30** (`cubejs/cube`, pinned) against the integration stack's ClickHouse
25.8 bronze/silver seed; the six starter entities hand-written as Cube YAML
([conf/model](conf/model)), the mapping P2.13 will automate; JWTs signed as the harness would
sign them from a Principal. Reproduce: see [run.py](run.py); raw numbers in `results.json`.

## Adoption checklist

| # | Criterion | Result | Evidence |
| --- | --- | --- | --- |
| 1 | Golden questions answer correctly | **Pass**: 30/30 | [golden.yaml](golden.yaml) `golden`: counts, sums, averages, filtered measures, month buckets, date ranges, one- and two-hop joins, top-N |
| 2 | No double counting through joins (fan-out) | **Pass**: 5/5 | `fanout`: a measure on the "one" side sliced by the "many" side; the plain join overcounts in every case, Cube does not |
| 3 | Access from the user's role: domains, rows, members | **Pass**: 7/7 | s01–s07 below |
| 4 | SQL runs under the user's own database role | **Pass**, with condition C4 | s08–s11: a ClickHouse row policy on the role applies through Cube |
| 5 | Latency overhead small next to the query | **Pass** | warm p50 12.6 ms vs 5.6 ms direct; first query after start 4.0 s (model compile): condition C6 |
| 6 | Generated SQL available to validate and EXPLAIN | **Pass**: 35/35 | `/v1/sql` returns SQL + params; `EXPLAIN ESTIMATE` ran on every query |
| 7 | Model can be generated from the semantic store | **Pass** | one-to-one mapping, rules below |
| 8 | ClickHouse-specific correctness | **Pass only with C1–C3** | findings 1–3 |
| 9 | Operable by one developer | **Pass**, with condition C5 | one container; production needs Cube Store |

## Findings that change the build

1. **`CUBEJS_DB_CLICKHOUSE_READONLY=true` gives wrong numbers.** In that mode Cube's ClickHouse
   driver stops setting `join_use_nulls`, so rows with no match on the other side of a join come
   back as `''`/`0` instead of NULL: orphans merge into real empty values, and averages count
   them as zero (f05 averaged unmatched orders in at 0 revenue). The read-only guarantee belongs
   in ClickHouse anyway: `harness_ro` has `readonly = 2`, which blocks writes but allows query
   settings. *Condition C1.*
2. **Every seed table is a ReplacingMergeTree; `sql_table` counts unmerged versions.** With five
   newer versions not yet merged, a plain cube counted 50 vehicles where 45 exist (r01);
   `sql: SELECT * FROM … FINAL` counted 45 (r02). The seed dedupes on load, so its numbers look
   right; the real warehouse will not. *Condition C2.*
3. **Boolean dimensions on integer flags fail to filter.** Cube sends `"false"` as a string;
   `is_cancelled = 1` vs `'false'` is a ClickHouse type error. `toBool(is_cancelled)` parses it.
   *Condition C3.*
4. **The database role must never fall back to the default user.** Cube calls `driverFactory`
   to learn the SQL dialect, sometimes with no security context, and a config holding only
   `type` silently picks up `CUBEJS_DB_USER`. A first version of the config answered a token
   with no role as the default user. Throwing in the factory instead broke model compilation
   for every user. The working shape ([conf/cube.js](conf/cube.js)): `contextToOrchestratorId`
   refuses unknown roles (so each orchestrator, with its own pool and cache, is one role), and
   the factory gives anything without a known role an account that cannot log in.
   *Condition C4.*
5. **Refusals are not uniform.** Missing or forged tokens get 403; a user outside every
   policy gets 500 "You requested hidden member … make it visible using `public: true`"; an
   unknown role gets 500. The `CubeCompiler` must check access itself first (it holds the
   Principal) and map Cube's errors, never pass these messages to users.
6. **Multi-measure queries aggregate per measure (good, and different from a join).**
   "Orders and shipments by order status" counts all orders by status and shipments by their
   order's status separately, then joins on the dimension (f03). Adding a measure never changes
   another measure's number, which is the behaviour users expect; my first reference query
   assumed a join and was wrong.

Smaller notes: Cube adds `LIMIT 10000` to every query (the compiler must set `limit`
explicitly and report truncation); dimensions from a LEFT-joined cube produce a NULL group for
orphan keys (13 shipments have no trip, 18 no order, 20 no FC on the seed), which the summariser
should label rather than hide; `CUBEJS_DEV_MODE` must stay off outside local work because it
skips authentication.

## Conditions for adoption

| | Condition | Where |
| --- | --- | --- |
| C1 | `CUBEJS_DB_CLICKHOUSE_READONLY=false`; read-only enforced by the ClickHouse user (`readonly = 2`) | P2.13 compose, deployment |
| C2 | Cubes on ReplacingMergeTree tables use `sql: SELECT * FROM <table> FINAL` (engine known from the catalog) | P2.13 generator |
| C3 | Boolean dimensions on integer columns use `toBool(<column>)` | P2.13 generator |
| C4 | `cube.js` as in this spike: per-role orchestrators, no default-user fallback | P2.13 config, P3.5 |
| C5 | Production runs Cube Store for queue and cache (the spike used `CUBEJS_CACHE_AND_QUEUE_DRIVER=memory`) | deployment |
| C6 | Warm the model on start (one query per role) so the first user doesn't wait ~4 s | P3.5 startup |

## Latency and cost

35 timed queries (30 golden + 5 fan-out), Cube in memory-cache mode on a laptop:

| | p50 | p95 | max |
| --- | --- | --- | --- |
| Cube, first call | 29.1 ms | 109.3 ms | 4,019 ms (first query: model compile) |
| Cube, repeated (median of 5) | 12.6 ms | 27.0 ms | 31.5 ms |
| Cube's SQL run directly on ClickHouse | 5.6 ms | 19.2 ms | 31.9 ms |

Cube adds about 6 ms per query when warm. `EXPLAIN ESTIMATE` on the generated SQL: simple
queries read each table once; fan-out-safe queries read the "one" side's table twice (f01, f02,
f04, f05: key subquery plus re-join) and the two-measure query f03 four times. On the seed that
is at most 1,280 rows; on the warehouse it is 2-4x the scan of the plain join, the price of a
correct answer, and the number the P3.6 validator's cost limit should see.

## Mapping from the semantic store (for P2.13)

| Semantic store | Cube YAML |
| --- | --- |
| entity | cube; `sql_table: <table>`, or `sql: SELECT * FROM <table> FINAL` (C2) |
| `primary_key` | dimension with `primary_key: true` (required for fan-out safety; `public: false` unless it is also a member) |
| dimension `string`/`number`/`time` | same type, `sql: <column>` |
| dimension `boolean` | `type: boolean`, `sql: toBool({CUBE}.<column>)` (C3) |
| metric `count` | `type: count` (no column) |
| metric `count_distinct`/`sum`/`avg`/`min`/`max` | same type, `sql: <column>` |
| metric `filters` | measure `filters: [{sql: "{CUBE}.<column> <op> <value>"}]` |
| join (`keys`, `relationship`) | `joins: [{name, relationship, sql: "{CUBE}.<column> = {<to>.<to_column>}"}]`; the target's key column must be a dimension |
| entity `domain` | `access_policy`: `groups: [analyst, <domain>]` with `member_level: {includes: "*"}`; row filters per group from the security context |
| `certified` | not represented in Cube; the compiler only offers certified metrics where policy says so |

## Certification: proposed first ten

The exit gate asks for about ten certified metrics. Certifying is a Domain Head's act (P2.7,
`POST /semantic/entities/{entity}/metrics/{metric}/certification`), so this spike proposes
them rather than certifying them. Each one is checked against its reference query above.

| Domain | Metric | Checked by |
| --- | --- | --- |
| operations | `shipments.shipment_count` | g14, g18, g20, f03 |
| operations | `shipments.billed_value` | g15, g19, g21 |
| operations | `trips.trip_count` | g22, g24, g26 |
| operations | `trips.crates` | g23, f01 |
| operations | `vehicles.vehicle_count` | g27, g28, s06 |
| operations | `fulfilment_centres.fc_count` | g29, g30 |
| sales | `orders.order_count` | g01, g07, f03 |
| sales | `orders.revenue` | g02, g04, g08, g09, g10, f02 |
| sales | `orders.gross_order_value` | g03 |
| sales | `orders.cancelled_orders` | g06 |

## Checks

| Id | Check | Result |
| --- | --- | --- |
| s01 | No token | refused, 403 |
| s02 | Token signed with another secret | refused, 403 |
| s03 | User in no group | refused (500, hidden member) |
| s04 | Sales user on operations cubes | refused (500, hidden member) |
| s05 | Operations user reaching sales cubes through a join | refused (500, hidden member) |
| s06 | City-scoped user (row filter from the JWT) | Pune only, 5 vehicles, as on ClickHouse |
| s07 | ...asking for another city | no rows |
| s08 | Request as a role with a ClickHouse row policy | only that policy's rows |
| s09 | ...as a role without it | all 9 cities |
| s10 | Token without a database role | refused |
| s11 | Token naming an unknown role | refused |
| r01 | `sql_table` on a ReplacingMergeTree with 5 unmerged versions | 50 counted, 45 exist (the risk) |
| r02 | `SELECT … FINAL` on the same table | 45 |
