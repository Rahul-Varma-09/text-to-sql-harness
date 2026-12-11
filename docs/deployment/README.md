# Deployment

How the harness runs on-premises: four new VMs and one existing VM for Postgres. Only three
things run as containers: the `t2s-api` image (API, Celery worker, Beat), the `t2s-web`
image, and Cube with Cube Store. Redis, Qdrant, Postgres and ClickHouse are standalone
installations reached through connection settings, and DevOps run every database script: the
app never migrates a schema, and in production (`META_DB_STARTUP_WRITES=false`) writes nothing
to Postgres at start-up.

| VM | Runs | Ports others reach |
|---|---|---|
| App | containers: nginx + web, API, Celery worker, Celery Beat, Cube, Cube Store; Redis installed | 443 (public), 22 (deploy) |
| Qdrant | Qdrant, standalone | 6333 (App VM only) |
| Postgres (existing VM) | Postgres, standalone | 5432 (App VM; DevOps) |
| ClickHouse | ClickHouse, standalone, in UTC | 8123 (App VM), 9000 (DevOps, loaders) |
| LLM | the on-premises LLM | 8000 (App VM only) |

## Files

| File | What it is |
|---|---|
| [architecture.html](architecture.html) | Interactive drawing: every component, connection, port and setting; the CI/CD pipeline; open issues |
| [docker-commands.md](docker-commands.md) | Build and run commands for every container, VM by VM, plus the firewall table |
| [../../Dockerfile.backend](../../Dockerfile.backend) | One image for the API, the Celery worker and Beat; FastEmbed models baked in; checks at build time that every module imports and every shipped file parses |
| [../../Dockerfile.frontend](../../Dockerfile.frontend), [../../deployment/nginx.conf](../../deployment/nginx.conf) | The web app served by unprivileged nginx on 8080, which proxies `/api` to the API |
| [../../Dockerfile.cube](../../Dockerfile.cube), [../../Dockerfile.cubestore](../../Dockerfile.cubestore) | Cube with the harness's `cube.js` baked in (the model is mounted), and Cube Store as a non-root user |
| [sql/postgres.sql](sql/postgres.sql) | New server: creates `t2s_meta` and `t2s_memory`, every table and index, the schema ledger, then the start-up rows |
| [sql/postgres_upgrades/](sql/postgres_upgrades/) | Existing server: one script per migration, run in order from the server's `max(version)` |
| [sql/postgres_startup_rows.sql](sql/postgres_startup_rows.sql) | Every release: registers the shipped skill versions and, optionally, the first admin; safe to run again |
| [sql/clickhouse.sql](sql/clickhouse.sql) | The `bronze` and `silver` warehouse: 129 tables, 5 materialized views |
| [../runbook/release.md](../runbook/release.md) | Release gates, canary and rollback |

Neither SQL script creates users, roles, grants or row policies; the DBA
creates those. `tests/unit/scripts/test_deploy_sql.py` fails when
a script falls behind the migrations or `skills/`, or any script gains a user. All Postgres
scripts are generated: `uv run python scripts/deploy_sql.py`.

## Before this runs on-premises

- **E15:** the harness's only LLM adapter is `anthropic`. The LLM VM needs an
  adapter for its API, with a base URL setting, first.
- **E14:** CI can't run T3 or the release gate until the integration databases
  run on Linux.
- ClickHouse must run in UTC; in a local zone date answers shift at day
  boundaries.
- Qdrant takes no API key from the harness: firewall 6333 to the App VM.
- One Celery Beat is enough; more are safe (each scheduled run fires once, claimed in Redis, P10.9).
