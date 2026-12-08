#!/bin/bash
# One-time setup of the natively installed Postgres 17 (port T2S_PG_PORT) for the integration
# stack: the admin role, pg_stat_statements (the query log src_postgres reads), and the
# metadata and memory databases. Asks for the server's "postgres" password, then sudo for the
# restart. Safe to run again: it creates only what is missing.
set -euo pipefail
cd "$(dirname "$0")/../../.."
set -a; . tests/infra/compose.env; set +a
BIN=${PG_BIN:-/Library/PostgreSQL/17/bin}
SERVICE=${PG_SERVICE:-system/postgresql-17}
"$BIN/psql" -h 127.0.0.1 -p "$T2S_PG_PORT" -U postgres -d postgres -v ON_ERROR_STOP=1 \
  -v admin="$T2S_PG_ADMIN_USER" -v pw="$T2S_PG_ADMIN_PASSWORD" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN SUPERUSER PASSWORD %L', :'admin', :'pw')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'admin') \gexec
SELECT format('CREATE DATABASE %I OWNER %I', d, :'admin') FROM unnest(ARRAY['t2s_meta', 't2s_memory']) d
 WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = d) \gexec
SELECT format('ALTER SYSTEM SET shared_preload_libraries = %L',
              concat_ws(',', nullif(current_setting('shared_preload_libraries'), ''), 'pg_stat_statements'))
 WHERE current_setting('shared_preload_libraries') NOT LIKE '%pg_stat_statements%' \gexec
ALTER SYSTEM SET pg_stat_statements.track = 'all';
SQL
echo "Restarting Postgres so pg_stat_statements loads (needs sudo)..."
sudo launchctl kickstart -k "$SERVICE"
sleep 3
"$BIN/pg_isready" -h 127.0.0.1 -p "$T2S_PG_PORT"
