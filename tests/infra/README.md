# Integration stack (T3)

Postgres 17 (with `pg_stat_statements`), ClickHouse 25.8, Qdrant, Redis (Celery broker) and
Cube Core 1.8 (over the ClickHouse seed),
published on `127.0.0.1` only. Ports and admin credentials live in `compose.env`; the
app-facing DSNs in `.env.integration` must agree (checked by `tests/unit/infra`).

```bash
make infra-up
```

ClickHouse's own diagnostic logs are kept small by `clickhouse/system_logs.xml` (mounted into
`config.d`): `trace_log` and `metric_log` are off and `text_log` keeps 3 days. On 2026-12-05
they had grown to several GB and their merges needed more memory than the container has, so
ClickHouse crashed shortly after every start. `system.query_log` stays on: ingestion reads it.

```bash
make infra-seed
```

```bash
make test-int
```

```bash
make infra-down
```

| Service | Host port | What's there |
| --- | --- | --- |
| Postgres | `T2S_PG_PORT` | `t2s_meta` (metadata store), `t2s_memory` (memory event log); no source data |
| ClickHouse | `T2S_CH_HTTP_PORT` | `bronze`, `silver` (the seed, source `dw_ch` over both: the exported DDL with generated rows, no FKs) |
| Qdrant | `T2S_QDRANT_PORT` | empty |
| Redis | `T2S_REDIS_PORT` | db 0 broker, db 1 results, db 2 memory cache |
| Cube | `T2S_CUBE_PORT` | serves the model generated into `T2S_CUBE_MODEL_DIR` (`CUBE_MODEL_DIR`); JWTs signed with `T2S_CUBE_API_SECRET` |

The harness queries the source as `harness_ro`, a ClickHouse user with `readonly = 2` (no
writes, but per-query limits allowed, which the adapter needs) and SELECT on `bronze`,
`silver` and `system.query_log`. A second role, `harness_pune` (`T2S_PUNE_USER`), has the
same grants and a row policy on `silver.sz_vehicle` that shows it only Pune's vehicles; every
other user keeps all rows through an explicit `all_rows` policy. Both roles are Cube users
(`CUBE_ROLE_PASSWORD__<role>`) and `SOURCE__DW_CH__QUERY_ROLES` in `.env.integration`, so the
row-policy tests (P3.7) can ask the same question as each.

For the Postgres adapter (P1.4, R3): a SELECT-only role sees no rows in
`information_schema.table_constraints`; read declared keys from `pg_catalog.pg_constraint`.

## Seed data (`testkit.seed`)

The real warehouse's ClickHouse schema (`testkit/seed/bronze_silver_schema.sql`, exported
DDL only) with about 10,500 deterministic generated rows across 129 tables; the 5
materialized views are created after the load. Join keys are drawn from pools owned by
master tables, so `relationships()` (129 joins) is the ground truth for relationship
inference and `alias_joins()` (27 raw-layer joins) what only a query log reveals.
`fake_tables()` gives the same data to `InMemorySourceAdapter` with `bronze`/`silver`
namespaces.

Two exported views (`silver.sz_da_badge_unlock_mv`, `silver.sz_enterprise_employee_mv`)
declare columns non-Nullable that their target tables hold as Nullable, so selecting from them
fails once the target has NULLs. Ingestion counts them as `profile_failed` and goes on; the
fix belongs in the warehouse.
