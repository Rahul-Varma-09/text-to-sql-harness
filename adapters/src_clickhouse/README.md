# adapter_src_clickhouse

`SourceAdapter` for ClickHouse over HTTP, on clickhouse-connect's async client. Selected by
`SOURCE__<ID>__ADAPTER=clickhouse` through the `t2s.sources` entry point.

```
SOURCE__DW_CH__ADAPTER=clickhouse
SOURCE__DW_CH__HOST=<host>
SOURCE__DW_CH__PORT=8123
SOURCE__DW_CH__USER=harness_ro
SOURCE__DW_CH__PASSWORD=<password>
SOURCE__DW_CH__DATABASE=silver,bronze
SOURCE__DW_CH__SECURE=false
SOURCE__DW_CH__ROLE=harness_ro
```

`SECURE=true` connects over TLS. An empty `PORT` means 8123 (8443 with TLS); an empty `USER` is
ClickHouse's `default`. `HOST` and `DATABASE` are required, and errors name the missing keys.
`DATABASE` lists the databases the
source covers, comma-separated; each becomes an object namespace (`silver.sz_trip`), and the
first is the client's default database.

| Operation | How |
| --- | --- |
| `introspect` | `system.tables` + `system.columns` of the configured databases: kind (table, view, materialized view), columns with native types and nullability, sort, primary and partition keys as expressions, `total_rows` |
| `profile(ref, sample_rows)` | One query over `LIMIT sample_rows`: `countIf(isNull)`, `uniq` (sketch), and for comparable scalar types `min`, `max` and `approx_top_count(INGEST_PROFILE_TOP_K)`; arrays, maps and the like get counts only |
| `read_query_log(since, limit)` | Finished SELECTs from `system.query_log` that touch or name any of the databases (a bare `count()` is answered from metadata and logs no databases) |
| `value_overlap(child, col, parent, col, sample_rows)` | `uniqExact` over a `LIMIT` sample of non-null child values, and how many are `IN` the parent column (relationship evidence, P1.7) |
| `explain` | `EXPLAIN ESTIMATE` summed rows (None when there's nothing to estimate) plus the `EXPLAIN` plan |
| `execute` | Row cap and time limit as per-query settings (`max_result_rows` with `break`, `max_execution_time` with `throw`), so the server stops the work |

## Requirements on the ClickHouse side

- **The source's user is read-only with `readonly = 2`**: no writes, but per-query settings
  allowed. With `readonly = 1` the adapter can't set its limits and queries fail.
- It needs `SELECT` on each database and on `system.query_log`.

## Roles

Queries run as the configured `USER`. A principal may use the source only when its database role
(from the app-role mapping) equals `SOURCE__<ID>__ROLE`; any other role is refused with
`AccessDeniedError`. Per-principal ClickHouse roles come with the executor (P3.7).

## Errors

ClickHouse codes map to the port's errors: 164/497 to `AccessDeniedError`, 158/159/396 to
`QueryLimitExceededError`, 516 and connection failures to `SourceUnavailableError`,
everything else to `QueryFailedError`. Connection errors are scrubbed of the password by the registry and ingestion.

## Tests

`tests/unit/adapters/src_clickhouse` runs the adapter against a stub client (SQL shape,
settings, mapping, error translation). `tests/integration/src_clickhouse` runs
`SourceAdapterContract` and ClickHouse-specific checks on the seed, building the adapter
through the entry point from `.env.integration`.
