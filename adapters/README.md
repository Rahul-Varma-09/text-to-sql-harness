# Adapters

Each adapter is its own uv workspace package in `adapters/<name>/` with its own
`pyproject.toml`, implementing one port from `harness.core`. Naming: distribution
`t2s-adapter-<name>`, import package `adapter_<name>` (e.g. `adapter_llm`). Add it to the root
`dev` dependency group and `[tool.uv.sources]` so tests can import it. The harness never imports an
adapter; configuration selects it.

Every adapter runs its port's contract suite from `testkit.contracts` by subclassing it and
overriding the implementation fixture (see `tests/contract/core/test_fakes_contract.py`). The
fake variant runs in T2; the real engine reruns the same suite in T3.

Built: `llm` (P0.5), `store_postgres` (P1.1), `src_clickhouse` (P1.3), `vector_qdrant` (P2.8),
`compiler_cube` (P3.5), `cache_redis` (P3.10). Planned: `src_postgres` (P1.4),
`src_mongodb` (P5.4), `src_cassandra` (P5.5), `fed_trino` (P5.6), `orch_hermes` (P6.8),
`orch_scion` (P10.2).

Adapters are found through entry points, never imported by the app: `t2s.stores` (by
`META_DB_ADAPTER`) and `t2s.sources` (by `SOURCE__<ID>__ADAPTER`, factory signature
`(source_id, SourceSettings, Settings, Clock) -> SourceAdapter`), `t2s.vectors` (by
`VECTOR_ADAPTER`) `t2s.compilers` (by `SEMANTIC_ENGINE`, factory
`(Settings, Clock) -> QueryCompiler`) and `t2s.caches` (`redis` when `MEMORY_CACHE_URL` is set,
else `memory`).
