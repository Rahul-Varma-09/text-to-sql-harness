# testkit

Shared test tooling. Importable in tests (pytest puts the repo root on the path); not part of
the shipped package.

## Contract suites (`testkit.contracts`)

One class per port: `ClockContract`, `EventStoreContract`, `LlmClientContract`,
`SourceAdapterContract`, `VectorStoreContract`. Subclass one in a `Test*` class and override
its fixtures; every test is inherited.

```python
class TestQdrantVectorStore(VectorStoreContract):
    @pytest.fixture
    def store(self) -> VectorStore:
        return QdrantVectorStore(...)
```

`SourceAdapterContract` also needs engine-specific fixtures: `seeded_ref`, `select_query`
(at least two rows), `expected_rows`, and `write_query` (must raise `AccessDeniedError` under
the read-only role). `LlmClientContract` takes an optional `llm_request` override, e.g. a
recorded request for replay mode. Suites generate unique stream and collection names so they
can share a real database in T3.

## Seed (`testkit.seed`)

The real warehouse's ClickHouse DDL (`bronze_silver_schema.sql`: databases `bronze` and
`silver`, 129 tables, 5 materialized views, no data) with deterministic generated rows.

- `ddl.parse()` / `statements()`: the export as structured tables and views, and its
  statements in file order (executed verbatim).
- `schema.POOLS`: the join keys the data honours, each owned by one master table
  (`fc_code` by `silver.sz_fc_master`, `trip_id` by `silver.sz_trip`...). `relationships()` is
  the ground truth a name rule can find; `alias_joins()` the raw-layer spellings
  (`fccode`, `shipmentid`) only a query log reveals.
- `generate()`: about 10,500 rows, cached; values follow each column's type and name.
- `load_clickhouse(infra)` loads it idempotently and creates the read-only `harness_ro` user;
  `fake_tables(names=None)` builds namespaced `FakeTable`s for `InMemorySourceAdapter` (pass a
  few qualified names in unit tests to stay within the 1 s limit).
- `python -m testkit.seed` (`make infra-seed`) loads the running stack.

See [tests/infra](../tests/infra/README.md).

## Shared rigs

Fixtures more than one test module uses live here, never in a test module: mypy sees a test
module imported by another as two modules and refuses to check the repo.

| Module | What |
|---|---|
| `asklab` | `Lab`: the scripted ask pipeline in one container, with `ASHA` and friends |
| `mcp` | The MCP client side: `_url(lab)` (the server's path), `_token(...)` issuing a capability token, `McpClient`, `_mcp(...)` (P6.6) |
| `governed` | The governed orchestration `Rig` (real token service and gateway around the in-process orchestrator), `task(...)`, `SETTLE` (P6.7) |
| `agent_runtime` | The agent runtime `Rig`: scripted `Model`, recording `Gateway`, `Board`, `envelope(...)`, `SEARCH` / `FINISH` steps (P9.2) |
| `enrichment` | The enrichment `Lab`: fake tables, the scripted `answer`, ingestion with the enrichment stage (P2) |
| `attacks` | Attack fixtures for the security suite (P10.6) |
| `semantic` | The starter semantic model with only the metrics a test names certified: `load_starter`, `copy_starter` (as YAML in a folder), `with_certified`. Use it for anything about certification; the committed model's certifications change as Domain Heads work |
