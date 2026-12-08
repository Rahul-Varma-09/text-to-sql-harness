# t2s-adapter-compiler-cube

The `QueryCompiler` port on Cube Core (P3.5), selected by `SEMANTIC_ENGINE=cube` through the
`t2s.compilers` entry point. Needs `CUBE_API_URL` and `CUBE_API_SECRET`.

- `compile(plan, principal)`: the plan as a Cube query (`to_cube_query`), sent to `/v1/sql`.
  Cube's parameters are inlined as quoted literals (`inline_params`), the way Cube's driver
  for the plan's engine sends them, so the statement validated and EXPLAINed (P3.6) is the one
  that runs: ClickHouse's `?` in order with backslash escapes, Postgres' numbered `$1`
  (P5.3) with doubled quotes and backslashes kept as text. `native` holds the Cube query.
- `execute(plan, principal)`: `/v1/load`, columns in the order dimensions, time bucket
  (`<dimension>.<granularity>`), metrics; numbers and booleans converted from Cube's strings;
  `plan.fetch_limit` rows asked for, `plan.limit` kept, `truncated` set when more came back.
- `warm(db_roles)`: one `/v1/meta` per role at startup, so the model is compiled before the
  first user asks (spike condition C6).

Security context: a JWT (HS256, `CUBE_API_SECRET`) with `db_role` and `groups`
(`all_domains`, plus `domain_<d>` for domains the principal heads). A principal without a
database role is refused before Cube is called. Cube's refusals (401/403, 500 "hidden
member", unknown role) become `AccessDeniedError`; other failures `QueryFailedError`,
timeouts `QueryLimitExceededError`, connection errors `SourceUnavailableError`. Cube's own
messages are logged, never returned.

Filters: text and numbers map to Cube's `equals`/`notEquals` (one or several values),
`gt`/`gte`/`lt`/`lte`, `contains`, `set`/`notSet`; numeric `between` to `gte` and `lte`;
time dimensions to `inDateRange`, `afterDate`, `afterOrOnDate`, `beforeDate`,
`beforeOrOnDate`. Filters on metrics are HAVING conditions in Cube.
