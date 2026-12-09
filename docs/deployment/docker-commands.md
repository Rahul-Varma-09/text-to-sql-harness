# Docker build and run commands

Every component of the deployment in [architecture.html](architecture.html), VM by VM. Replace
`<…>` placeholders; `<tag>` is the git commit the release gates passed on (`git rev-parse
--short HEAD`). Images are pinned to the versions the integration stack runs.

| VM | Containers |
|---|---|
| **App VM** | `t2s-web` (nginx), `t2s-api`, `t2s-worker`, `t2s-beat`, `t2s-redis`, `t2s-cube`, `t2s-cubestore` |
| **Qdrant VM** | `t2s-qdrant` |
| **Postgres: existing VM** | `t2s-postgres`, or the Postgres already running there |
| **ClickHouse VM** | `t2s-clickhouse` |
| **LLM VM** | the on-premises LLM |

Settings: every `.env.example` key goes into `/etc/t2s/app.env` on the App VM, without
secrets; secrets go one file per key into `/etc/t2s/secrets/` (`SECRETS_DIR`, P10.4) with
mode 600. `APP_ENV=prod` refuses a secret written in the env file.

## 1. Build (CI, from the repository root)

```bash
docker build -f docs/deployment/docker/api.Dockerfile -t <registry>/t2s-api:<tag> .
```

```bash
docker build -f docs/deployment/docker/web.Dockerfile -t <registry>/t2s-web:<tag> .
```

```bash
docker push <registry>/t2s-api:<tag>
```

```bash
docker push <registry>/t2s-web:<tag>
```

`t2s-api` is one image for the API, the Celery worker and Celery Beat. Redis, Cube, Cube Store,
Postgres, ClickHouse and Qdrant run their official images; nothing is built for them.
The API image bakes in the FastEmbed models (`--build-arg DENSE_MODEL=… SPARSE_MODEL=…` must
match `VECTOR_DENSE_MODEL` / `VECTOR_SPARSE_MODEL`), so no VM needs internet access at run time.

## 2. App VM

One Docker network; only nginx publishes a port to the outside. The API's port is bound to
localhost for health checks.

```bash
docker network create t2s
```

```bash
docker volume create t2s-semantic && docker volume create t2s-cube-model && docker volume create t2s-redis && docker volume create t2s-cubestore && docker volume create t2s-beat
```

`t2s-semantic` is the semantic store (certifications write to it, so it outlives a deploy);
`t2s-cube-model` is the Cube model the API generates from it, which Cube reads.

### Redis (cache, Celery broker and results)

```bash
docker run -d --name t2s-redis --network t2s --restart unless-stopped \
  -v t2s-redis:/data \
  redis:7.4-alpine redis-server --appendonly yes --requirepass "$(cat /etc/t2s/secrets/REDIS_PASSWORD)"
```

App settings: `MEMORY_CACHE_URL`, `CELERY_BROKER_URL` and `CELERY_RESULT_BACKEND` =
`redis://:<password>@t2s-redis:6379/<db>` (written to `SECRETS_DIR`, as they hold the password).

### Cube Store (Cube's cache and queue in production, spike condition C5)

One container, which acts as both router and worker. A separate router and workers only pay
off with pre-aggregations, and the harness's Cube model defines none. Without Cube Store, Cube
falls back to an in-memory cache and queue (`CUBEJS_CACHE_AND_QUEUE_DRIVER=memory`, as dev
and tests run): it works, but loses the cache on every restart and is not meant for
production.

```bash
docker run -d --name t2s-cubestore --network t2s --restart unless-stopped \
  -e CUBESTORE_REMOTE_DIR=/cube/data \
  -v t2s-cubestore:/cube/data \
  cubejs/cubestore:v1.8.30
```

### Cube (semantic layer API)

`cube.js` comes from the release's checkout (`semantic/cube_conf/cube.js`), copied to
`/etc/t2s/cube/cube.js` by the deploy job.

```bash
docker run -d --name t2s-cube --network t2s --restart unless-stopped \
  -e CUBEJS_API_SECRET="$(cat /etc/t2s/secrets/CUBE_API_SECRET)" \
  -e CUBEJS_DEV_MODE=false \
  -e CUBEJS_LOG_LEVEL=warn \
  -e CUBEJS_CACHE_AND_QUEUE_DRIVER=cubestore \
  -e CUBEJS_CUBESTORE_HOST=t2s-cubestore \
  -e CUBEJS_CUBESTORE_PORT=3030 \
  -e CUBEJS_DB_CLICKHOUSE_READONLY=false \
  -e SOURCE__DW_CH__ADAPTER=clickhouse \
  -e SOURCE__DW_CH__HOST=<clickhouse-vm> \
  -e SOURCE__DW_CH__PORT=8123 \
  -e SOURCE__DW_CH__DATABASE=silver \
  -e CUBE_ROLE_PASSWORD__harness_ro="$(cat /etc/t2s/secrets/SOURCE__DW_CH__PASSWORD)" \
  -v /etc/t2s/cube/cube.js:/cube/conf/cube.js:ro \
  -v t2s-cube-model:/cube/conf/model:ro \
  cubejs/cube:v1.8.30
```

Add `SOURCE__DW_PG__*` (host `<postgres-vm>`, port 5432) and its `CUBE_ROLE_PASSWORD__<role>` when
the Postgres warehouse source is used; one `CUBE_ROLE_PASSWORD__<role>` per database role
users query as (`SOURCE__<ID>__QUERY_ROLES`). App settings: `CUBE_API_URL=http://t2s-cube:4000`,
`CUBE_MODEL_DIR=/app/semantic/cube_model`.

### Database migrations (once per release, before the API starts)

On a new server, run [sql/postgres.sql](sql/postgres.sql) once instead (it creates the
databases and records every migration). Each release then applies only what is new:

```bash
docker run --rm --network t2s --env-file /etc/t2s/app.env \
  -e SECRETS_DIR=/run/secrets/t2s -v /etc/t2s/secrets:/run/secrets/t2s:ro \
  <registry>/t2s-api:<tag> python -m adapter_store_postgres up
```

### API

```bash
docker run -d --name t2s-api --network t2s --restart unless-stopped \
  --env-file /etc/t2s/app.env \
  -e SECRETS_DIR=/run/secrets/t2s -v /etc/t2s/secrets:/run/secrets/t2s:ro \
  -v t2s-semantic:/app/semantic/model \
  -v t2s-cube-model:/app/semantic/cube_model \
  -p 127.0.0.1:8080:8080 \
  <registry>/t2s-api:<tag>
```

### Celery worker and Beat (scheduled jobs)

```bash
docker run -d --name t2s-worker --network t2s --restart unless-stopped \
  --env-file /etc/t2s/app.env \
  -e SECRETS_DIR=/run/secrets/t2s -v /etc/t2s/secrets:/run/secrets/t2s:ro \
  -v t2s-semantic:/app/semantic/model \
  -v t2s-cube-model:/app/semantic/cube_model \
  <registry>/t2s-api:<tag> celery -A app.worker worker --loglevel=INFO
```

```bash
docker run -d --name t2s-beat --network t2s --restart unless-stopped \
  --env-file /etc/t2s/app.env \
  -e SECRETS_DIR=/run/secrets/t2s -v /etc/t2s/secrets:/run/secrets/t2s:ro \
  -v t2s-beat:/app/.cache \
  <registry>/t2s-api:<tag> celery -A app.worker beat --loglevel=INFO --schedule=/app/.cache/celerybeat-schedule
```

Run exactly one Beat. The worker mounts the semantic volumes because ingestion regenerates the
Cube model.

### Web (nginx: the app, and the API behind it)

```bash
docker run -d --name t2s-web --network t2s --restart unless-stopped \
  -e API_UPSTREAM=t2s-api:8080 -e API_BASE_PATH=/api \
  -p 80:80 \
  <registry>/t2s-web:<tag>
```

Put TLS on 443 at the load balancer in front, or mount a certificate into nginx. Set
`API_CORS_ORIGINS` to the public origin and `API_DOCS_ENABLED=false`.

## 3. Qdrant VM

```bash
docker volume create t2s-qdrant
```

```bash
docker run -d --name t2s-qdrant --restart unless-stopped \
  -p 6333:6333 -p 6334:6334 \
  -v t2s-qdrant:/qdrant/storage \
  qdrant/qdrant:v1.20.0
```

App setting: `VECTOR_URL=http://<qdrant-vm>:6333` (the REST port; 6334 is gRPC, unused today).
The harness sends no Qdrant API key, so allow 6333 only from the App VM at the firewall.

## 4. Postgres (existing VM)

Postgres runs on a VM you already have. If Postgres 17 already runs there, skip the two
commands below and run only the SQL, with `psql -h <postgres-vm>`.

```bash
docker volume create t2s-pgdata
```

```bash
docker run -d --name t2s-postgres --restart unless-stopped \
  -e POSTGRES_PASSWORD_FILE=/run/secrets/pg_superuser \
  -v /etc/t2s/secrets/PG_SUPERUSER_PASSWORD:/run/secrets/pg_superuser:ro \
  -v t2s-pgdata:/var/lib/postgresql/data \
  -p 5432:5432 \
  postgres:17 -c shared_preload_libraries=pg_stat_statements
```

Then, once, as the DBA (creates `t2s_meta` and `t2s_memory` with every table):

```bash
docker exec -i t2s-postgres psql -U postgres -d postgres -v ON_ERROR_STOP=1 < docs/deployment/sql/postgres.sql
```

Create the app's login and grant it both databases (not scripted here: users are the DBA's).
App settings: `META_DB_ADAPTER=postgres`, `META_DB_HOST=<postgres-vm>`, `META_DB_PORT=5432`,
`META_DB_DATABASE=t2s_meta`, `MEMORY_DB_*` likewise with `t2s_memory`.

## 5. ClickHouse VM

The server must run in **UTC**: in a local zone, date ranges and buckets shift at day
boundaries (the golden set's oracle fell to 96/110 on `Asia/Kolkata`).

```bash
docker volume create t2s-clickhouse
```

```bash
docker run -d --name t2s-clickhouse --restart unless-stopped \
  --ulimit nofile=262144:262144 \
  -e TZ=UTC \
  -e CLICKHOUSE_DB=silver \
  -e CLICKHOUSE_USER=<dba> \
  -e CLICKHOUSE_PASSWORD_FILE=/run/secrets/ch_dba \
  -v /etc/t2s/secrets/CH_DBA_PASSWORD:/run/secrets/ch_dba:ro \
  -v t2s-clickhouse:/var/lib/clickhouse \
  -p 8123:8123 -p 9000:9000 \
  clickhouse/clickhouse-server:26.10
```

Then, once, the warehouse schema (skip on an existing warehouse):

```bash
docker exec -i t2s-clickhouse clickhouse-client --user <dba> --password "$(cat /etc/t2s/secrets/CH_DBA_PASSWORD)" --multiquery < docs/deployment/sql/clickhouse.sql
```

The harness and Cube use HTTP on 8123 (`SOURCE__DW_CH__PORT`); 9000 (native) is for the DBA and
loading pipelines. Create the read-only login (`SOURCE__DW_CH__USER`, role `harness_ro`) and
its row policies as the DBA.

## 6. LLM VM (on-premises)

The LLM runs on its own VM and serves an HTTP API on one port (`<llm-port>`; 8000 below).
How it is installed and which model it serves is up to the team that runs it; nothing here
builds or runs it.

**The harness cannot call it yet:** its only LLM adapter is `anthropic` (`LLM_SMALL_ADAPTER`,
`LLM_FRONTIER_ADAPTER`). An adapter for the on-premises LLM's API, with a base URL setting,
is needed first (backlog E15). Its prices go in `config/llm_prices.toml` so the cost ledger
keeps counting.

## 7. Ports to open

| From | To | Port | What |
|---|---|---|---|
| Users | App VM | 443 (80 → redirect) | Web app and API through nginx |
| App VM | Qdrant VM | 6333 | Qdrant REST (API, worker) |
| App VM | Postgres (existing VM) | 5432 | Postgres: metadata, memory, Postgres warehouse (API, worker, Cube) |
| App VM | ClickHouse VM | 8123 | ClickHouse HTTP (API, worker, Cube) |
| App VM | LLM VM | 8000 | LLM API (API, worker) |
| CI runner | App VM | 22 | Deploy over SSH |
| DBA / pipelines | ClickHouse VM | 9000 | Native protocol: loads, admin |

Inside the App VM only (Docker network, never published): API 8080, Redis 6379, Cube 4000,
Cube Store 3030.
