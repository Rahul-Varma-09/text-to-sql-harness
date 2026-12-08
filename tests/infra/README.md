# Integration stack (T3)

Postgres 17 (with `pg_stat_statements`) and ClickHouse run **natively** on this machine;
Qdrant, Redis (Celery broker) and Cube Core 1.8 (over the ClickHouse seed and its Postgres
copy) run in Docker. Everything listens on `127.0.0.1` only. Ports and admin credentials live
in `compose.env`; the app-facing DSNs in `.env.integration` must agree (checked by
`tests/unit/infra`). Cube, in its container, reaches the native databases through
`host.docker.internal`.

Once per machine, set up the native databases (both scripts are safe to run again):

```bash
tests/infra/native/postgres_setup.sh
```

```bash
tests/infra/native/clickhouse_setup.sh
```

`postgres_setup.sh` works on the installed Postgres 17 service (`/Library/PostgreSQL/17`,
port `T2S_PG_PORT`; override with `PG_BIN` and `PG_SERVICE`): it creates the admin role and
the `t2s_meta` and `t2s_memory` databases, and loads `pg_stat_statements`. It asks for the
server's `postgres` password and, for the restart, sudo. `clickhouse_setup.sh` runs the
Homebrew `clickhouse` as a login agent (`com.t2s.clickhouse`) on `T2S_CH_HTTP_PORT`, with its
data in `$(brew --prefix)/var/lib/clickhouse` and logs in `$(brew --prefix)/var/log/clickhouse-server`.

Then start the containers:

```bash
make infra-up
```

ClickHouse's own diagnostic logs are kept small by `native/clickhouse_system_logs.xml`
(copied into its `config.d`): `trace_log` and `metric_log` are off and `text_log` keeps 3
days. On 2026-12-05 they had grown to several GB and their merges needed more memory than the
old container had, so ClickHouse crashed shortly after every start. `system.query_log` stays
on: ingestion reads it. The query history from before the move to the native server (when it
ran in Docker, 25.8) is kept in `default.query_log_from_docker`.

```bash
make infra-seed
```

```bash
make test-int
```

```bash
make infra-down
```

`make infra-down` removes only the containers and their volumes; the native databases keep
their data.

| Service | Host port | What's there |
| --- | --- | --- |
| Postgres (native) | `T2S_PG_PORT` | `t2s_meta` (metadata store), `t2s_memory` (memory event log), and `T2S_PG_WAREHOUSE_DB` (`t2s_wh`): the seed's 7 modelled silver tables, source `dw_pg` |
| ClickHouse (native) | `T2S_CH_HTTP_PORT` | `bronze`, `silver` (the seed, source `dw_ch` over both: the exported DDL with generated rows, no FKs) |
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

The Postgres source `dw_pg` (P1.4, P5.3) is the same data, loaded by
`python -m testkit.seed postgres` (part of `make infra-seed`) into `t2s_wh`: the tables the
starter model reads (`PG_TABLES`), ClickHouse types as their Postgres counterparts, primary
keys and the foreign keys along the model's joins declared (each only where the data satisfies
it). `harness_ro` and `harness_pune` are Postgres login roles too, with the same passwords,
`default_transaction_read_only`, and SELECT on `silver`; row-level security on
`silver.sz_vehicle` mirrors the ClickHouse policy (`pune_only` for `harness_pune`, `all_rows`
for `harness_ro`). `harness_ro` holds `pg_read_all_stats`, so the adapter reads
`pg_stat_statements`. The load creates the database, roles and extension itself; it is idempotent (the schema
is dropped and rebuilt). Cube reaches it as `SOURCE__DW_PG__*` in `compose.yaml`; the generated
model only has a cube on it when a test asks for the test-only `pg_vehicles` entity
(`write_starter_model(settings, postgres=True)`), so retrieval and the replays never see it.

For the Postgres adapter: a SELECT-only role sees no rows in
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
