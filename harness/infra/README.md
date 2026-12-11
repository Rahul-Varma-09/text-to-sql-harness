# harness.infra

Connectivity of every component the app depends on, for the Infra page
(`GET <ROUTE_ADMIN>/infra`, admins only).

- `Probe`: one component: key, name, kind (`metadata`, `source`, `vectors`, `cache`,
  `semantic`, `llm`, `jobs`), where it is (`host:port`), whether the app needs it, and a
  `check`: one async round trip returning what answered (a server version, the models
  served). No `check` means the component isn't configured (its settings are empty) or is
  deliberately not probed (a paid API, or LLM answers replayed from recordings); `reason`
  says which.
- `InfraMonitor.check()` runs every probe at once, each bounded by `INFRA_PROBE_TIMEOUT_S`,
  and returns an `InfraReport`. A probe that raises or times out is `down` with the reason;
  it never fails the others or the request.
- Nothing in a report carries a secret: details are scrubbed of every configured secret and
  of URL user-info, and `target` is host and port only (`endpoint`).

The app builds the probes from the running container (`app/infra.py`):

| Component | Check |
| --- | --- |
| Metadata store | `StoreBundle.ping()` (Postgres: `server_version`) |
| Each source | `SourceRegistry.test_connection` |
| Vector store | `VectorStore.ping()` (Qdrant: server version) |
| Cache | a read of one key (Redis when `MEMORY_CACHE_URL` is set) |
| Cube | `GET <CUBE_API_URL>/readyz`; not configured when `CUBE_API_URL` is empty |
| LLM, per tier | `openai_compat`: `GET <LLM_<TIER>_BASE_URL>/models`, noting when the configured model isn't served; `anthropic` and replay/fake modes: not probed |
| Job broker, workers | Celery broker connection and a worker ping; not configured without `CELERY_BROKER_URL` |
