# t2s-harness

Governed text-to-SQL harness: certified-metric answers through a semantic layer, insights and
Laya verdicts, forecasts, and governed agents. The full plan, with phases, task IDs and exit
gates, is in [Text-to-SQL Harness — Development Plan.md](<Text-to-SQL Harness — Development Plan.md>).

## Layout

| Path | What lives there |
| --- | --- |
| `harness/` | Domain modules, one package each, talking only through their interfaces (`harness/<module>/README.md`) |
| `adapters/` | One uv workspace package per adapter (engines, vector store, LLM, orchestrators), selected by configuration |
| `app/` | FastAPI application layer: routers mounted from settings |
| `web/` | React app (Vite, TypeScript, Tailwind), built once and configured at runtime ([web/README.md](web/README.md)) |
| `skills/` | Versioned agent skills (`SKILL.md` folders) loaded from `SKILLS_DIR` |
| `testkit/` | Shared test tooling, including one contract suite per port (`testkit/contracts`); dev-only |
| `scripts/` | Repository checks run in T0 |
| `tests/` | Tests by tier (`tests/README.md`) |

## Getting started

Requires [uv](https://docs.astral.sh/uv/), git and Node 22. uv installs the pinned Python (`.python-version`).

```bash
make install
```

```bash
cp .env.example .env
```

Then set the values marked REQUIRED in `.env`: the enterprise login service's `AUTH_LOGIN_URL`, `AUTH_VALIDATE_URL` and `AUTH_LOGOUT_URL`, `AUTH_PSEUDONYM_KEY` and `GOV_TOKEN_SIGNING_KEY`. People sign in with their enterprise user id and password; `AUTH_ROLE_MAP` turns their enterprise roles into harness roles (see [harness/auth](harness/auth/README.md)). Nobody is created in the app. With the default `META_DB_ADAPTER=memory`, sessions reset when the API restarts. To keep them, use Postgres: set `META_DB_ADAPTER=postgres` and the `META_DB_HOST`, `META_DB_PORT`, `META_DB_USER`, `META_DB_PASSWORD`, `META_DB_DATABASE` properties, then run `make db-migrate` (see [adapters/store_postgres](adapters/store_postgres/README.md)). Startup
fails with a list of every missing or invalid key; see [harness/config](harness/config/README.md).

```bash
make test
```

The test suite uses `.env.test` (fakes, replayed LLM, no network) regardless of your `.env`.

```bash
make dev-api
```

Questions compile through Cube: for your own Cube beside the API, see
[infra/dev/README.md](infra/dev/README.md) (`make dev-cube-up`).

Then open `http://<API_HOST>:<API_PORT><API_BASE_PATH>/<API_VERSION><ROUTE_HEALTH>` (with the defaults, `http://127.0.0.1:8080/api/v1/health`). For the web app, see [web/README.md](web/README.md) (`make web-install`, then `make web-dev`).

`make help` lists every target.

## Ground rules

1. Modules talk only through ports. `scripts/check_boundaries.py` refuses `harness.<other>.<internal>` imports and any `harness` → `app` import.
2. Nothing is hardcoded. Configuration comes from `.env` through one typed `Settings` object; ruff bans `os.environ` / `os.getenv` outside `harness/config`, and `scripts/check_hardcoded.py` refuses URL, host, port, DSN, API-path and model-ID literals in code (escape hatch: `# hardcode-ok: <reason>`).
3. Every task ships with its tests.
4. Fakes before infrastructure.
5. UI grows with the backend.
