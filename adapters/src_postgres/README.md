# adapter_src_postgres

`SourceAdapter` for Postgres (P1.4) on psycopg 3's async connection. Selected by
`SOURCE__<ID>__ADAPTER=postgres` through the `t2s.sources` entry point.

```
SOURCE__DW_PG__ADAPTER=postgres
SOURCE__DW_PG__HOST=<host>
SOURCE__DW_PG__PORT=5432
SOURCE__DW_PG__USER=harness_ro
SOURCE__DW_PG__PASSWORD=<password>
SOURCE__DW_PG__DATABASE=t2s_wh
SOURCE__DW_PG__SECURE=false
SOURCE__DW_PG__ROLE=harness_ro
SOURCE__DW_PG__QUERY_ROLES=harness_ro,harness_pune
```

`HOST`, `USER` and `DATABASE` are required, and errors name the missing keys. `DATABASE` names
**one** database: Postgres connects to one, and its schemas are the object namespaces
(`silver.sz_trip`). An empty `PORT` leaves libpq's default (5432). `SECURE=true` requires TLS
(`sslmode=require`); otherwise `prefer`.

| Operation | How |
| --- | --- |
| `introspect` | `pg_class` / `pg_attribute` / `pg_constraint` of every non-system schema: tables (also partitioned and foreign; partitions are left out), views and materialized views the user may SELECT, columns with `format_type` types and nullability, comments, **declared primary and foreign keys**, `reltuples` as the row estimate (None before the first ANALYZE, and for views). Objects an extension owns (`pg_stat_statements`) aren't data and are skipped |
| `profile(ref, sample_rows)` | One query over a `LIMIT sample_rows` sample: null count, `count(DISTINCT)` (as text for types without equality, like `json`), `min`/`max` for comparable types, top `INGEST_PROFILE_TOP_K` values for comparable and boolean columns |
| `read_query_log(since, limit)` | SELECT and WITH statements from `pg_stat_statements` in this database, looked up in the schema the extension lives in (so a role's `search_path` can't hide it); `()` when the extension is missing or unreadable |
| `value_overlap(child, col, parent, col, sample_rows)` | Distinct non-null child values in a sample, and how many the parent column holds, compared as text |
| `explain` | `EXPLAIN (FORMAT JSON)`: a sequential scan counts its table's `reltuples`, other scans their planned rows; the plan text from a plain `EXPLAIN` |
| `execute` | A `READ ONLY` transaction with `statement_timeout` set for it, so the server stops the work; `max_rows + 1` rows fetched to tell truncation |

## Requirements on the Postgres side

- The source's user can only read: `default_transaction_read_only = on` and SELECT grants (the
  adapter runs every read in a READ ONLY transaction anyway).
- For the query log: `pg_stat_statements` in `shared_preload_libraries`, the extension created
  in the database, and `pg_read_all_stats` granted to the user (otherwise only its own
  statements are readable).
- A SELECT-only role sees no rows in `information_schema.table_constraints`; keys are read from
  `pg_catalog.pg_constraint`, which it can read.

## Roles

The adapter connects as `USER`, and a principal may use it directly only when its database role
equals `SOURCE__<ID>__ROLE`; any other role is refused with `AccessDeniedError`. Other roles in
`QUERY_ROLES` reach the source through Cube, which logs in as each role
(`CUBE_ROLE_PASSWORD__<role>`), so Postgres' own grants and row-level security apply (P5.3).

## Errors

`insufficient_privilege` and `read_only_sql_transaction` become `AccessDeniedError`,
`query_canceled` (the statement timeout) `QueryLimitExceededError`, login failures and
connection errors `SourceUnavailableError`, everything else `QueryFailedError`, with the first
line of the message only.

## Tests

`tests/unit/adapters/src_postgres` covers the pure helpers (connection properties, type classes,
values, error translation). `tests/integration/src_postgres` runs `SourceAdapterContract` and
Postgres-specific checks (declared keys, profiles, query log, limits) on the seed's Postgres
copy, building the adapter through the entry point from `.env.integration`.
