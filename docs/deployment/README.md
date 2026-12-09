# Deployment

How the harness runs on-premises: four new VMs and one existing VM for Postgres, two images we build, and the
scripts that create the databases.

| VM | Runs | Ports others reach |
|---|---|---|
| App | nginx + web, API, Celery worker, Celery Beat, Redis, Cube, Cube Store | 443 (public), 22 (deploy) |
| Qdrant | Qdrant | 6333 (App VM only) |
| Postgres (existing VM) | Postgres | 5432 (App VM only) |
| ClickHouse | ClickHouse, in UTC | 8123 (App VM), 9000 (DBA, loaders) |
| LLM | the on-premises LLM | 8000 (App VM only) |

## Files

| File | What it is |
|---|---|
| [architecture.html](architecture.html) | Interactive drawing: every component, connection, port and setting; the CI/CD pipeline; open issues |
| [docker-commands.md](docker-commands.md) | Build and run commands for every container, VM by VM, plus the firewall table |
| [docker/api.Dockerfile](docker/api.Dockerfile) | One image for the API, the Celery worker, Beat and migrations; FastEmbed models baked in |
| [docker/web.Dockerfile](docker/web.Dockerfile), [docker/nginx.conf](docker/nginx.conf) | The web app served by nginx, which proxies `/api` to the API |
| [sql/postgres.sql](sql/postgres.sql) | Creates `t2s_meta` and `t2s_memory`, every table, and the migration ledger. Generated: `uv run python scripts/deploy_sql.py` |
| [sql/clickhouse.sql](sql/clickhouse.sql) | The `bronze` and `silver` warehouse: 129 tables, 5 materialized views |
| [../runbook/release.md](../runbook/release.md) | Release gates, canary and rollback |

Neither SQL script creates users, roles, grants or row policies; the DBA
creates those. `tests/unit/scripts/test_deploy_sql.py` fails when
`postgres.sql` falls behind the migrations or either script gains a user.

## Before this runs on-premises

- **E15:** the harness's only LLM adapter is `anthropic`. The LLM VM needs an
  adapter for its API, with a base URL setting, first.
- **E14:** CI can't run T3 or the release gate until the integration databases
  run on Linux.
- ClickHouse must run in UTC; in a local zone date answers shift at day
  boundaries.
- Qdrant takes no API key from the harness: firewall 6333 to the App VM.
- Run exactly one Celery Beat.
