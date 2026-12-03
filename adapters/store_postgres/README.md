# adapter_store_postgres

Postgres implementations of `UserStore`, `CatalogStore`, `AuditLog` and `EventStore`, with SQL
migrations. Selected by
`META_DB_ADAPTER=postgres` (with `META_DB_HOST`, `META_DB_PORT`, `META_DB_USER`, `META_DB_PASSWORD`,
`META_DB_DATABASE`, `META_DB_SECURE`; `conninfo()` turns them into a libpq connection string); the app finds `postgres_stores` through the
`t2s.stores` entry point, so nothing imports this package directly.

## Migrations

```bash
make db-migrate
```

```bash
make db-status
```

```bash
make db-rollback TO=1
```

`ENV_FILE` picks the database (for example `ENV_FILE=.env.integration make db-migrate`).

- Files: `adapter_store_postgres/migrations/NNNN_name.up.sql` and `.down.sql`, numbered from
  0001 without gaps, both directions required.
- `schema_migrations` records each applied version with a SHA-256 of its `up` SQL. Editing an
  applied migration is refused; add a new one instead.
- Each step runs in its own transaction under an advisory lock, so concurrent migrators
  apply each migration once.
- The app refuses to start while migrations are pending (`SchemaNotReadyError`).

| Migration | Tables |
| --- | --- |
| `0001_auth` | `users`, `refresh_sessions`, `db_role_mappings` |
| `0002_catalog` | `catalog_sources`, `ingest_runs`, `catalog_objects`, `catalog_columns`, `column_profiles`, `artifacts`, `artifact_revisions`, `artifact_evidence` |
| `0003_audit` | `audit_log` (append-only) |
| `0004_object_details` | the source engine on `catalog_sources`, object details |
| `0005_events` | `events` (append-only): conversation memory, one stream per session |

`PostgresEventStore.append` takes a per-stream advisory lock for the transaction, checks
`expected_last_seq` against the stream's last `seq`, and inserts after it: concurrent appends
to one stream serialise with gap-free `seq` (tested with 20 at once), and other streams don't
wait.

## Tests

Unit tests cover discovery and planning (`tests/unit/adapters/store_postgres`). The
integration tier (`tests/integration/store_postgres`, needs `make infra-up`) applies, rolls
back and re-applies on a fresh database, refuses an edited migration, runs two migrators at
once, runs the port contract suites (users, catalog, audit, events, and session memory on top), and restarts the app to show users persist.
