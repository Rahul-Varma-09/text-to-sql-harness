# Tests

A test's tier is its directory. `testkit/pytest_tiers.py` (loaded by `tests/conftest.py`)
applies the marker, a per-test timeout and a per-tier time budget; a test anywhere else fails
collection.

| Directory | Marker | Tier | Per-test timeout | Tier budget | Runs | Infrastructure |
| --- | --- | --- | --- | --- | --- | --- |
| — | — | T0 static: `make static` | — | 30 s total | Every commit | None |
| `tests/unit/` | `unit` | T1 | 1 s | 60 s | Every commit | None: in-memory fakes only |
| `tests/contract/` | `contract` | T2 | 2 s | 20 s | Every commit | None: fake variants of each port |
| `tests/integration/` | `integration` | T3 | 120 s | 480 s | Merge, or when the change reaches it | Containers with the seed dataset |
| `tests/phase/p<n>/` | `phase(n)` | T4 | 300 s | 900 s | Nightly, pre-release | Containers + built web app |
| `tests/evals/` | `eval` | T5 | 900 s | — | Nightly, cost-capped | Live LLM |

Timeouts and budgets live in `[tool.pytest.ini_options]` (`tier_timeouts`, `tier_budgets`).
A test over its timeout fails; a tier whose tests add up to more than its budget fails the
run with `TIME BUDGET EXCEEDED`. An explicit `@pytest.mark.timeout(n)` on a test overrides
its tier's limit; use it only for tests that deliberately run slow work (as the plugin's own
tests do).

Engine markers (`clickhouse`, `postgres`, `mongodb`, `cassandra`, `trino`) are added by hand
to tests that need one engine, so `make test-int ENGINE=clickhouse` selects them.

T0–T2 never touch the network, a database, a container or a live LLM. T3 needs the stack in
[tests/infra](infra/README.md) (`make infra-up`) and runs with `ENV_FILE=.env.integration`.

## Commands

| Command | What runs |
| --- | --- |
| `make test` | T0, then T1 + T2 on tests affected by your changes (the default) |
| `make test-fast [BASE=ref] [ALL=1]` | T1 + T2 only: affected since `BASE`, or everything |
| `make test-all` | T0 + T1 + T2 on everything |
| `make test-int [ENGINE=...]` | T3 |
| `make test-phase P=n` / `make test-phases` | T4 for one phase / all phases |
| `make test-eval` | T5 against the live LLM (costs money; needs `LLM_API_KEY`) |
| `make record` | Refresh LLM replay recordings (costs money) |

`WORKERS=n` runs pytest-xdist with n workers. The default is serial: at today's size the
suite is faster without workers, because each one re-imports the dependencies.

## Browser smoke journeys (P4.7, T4)

`tests/phase/p4/test_smoke_journeys.py` is the Phase 4 exit gate: Playwright drives the real
built web app against the real API on the test stack's Cube and ClickHouse, with the model
replayed. Journeys: sign in, ask and watch it stream, the chart, rows and SQL; a follow-up;
feedback kept across a reload; a declined question; the narrow-screen menu; signing out.

- `make e2e` (or `make test-phase P=4`) runs them; it needs `make infra-up`. They use
  Playwright's own Chromium when installed (`uv run playwright install chromium`, as CI
  does), else the installed Google Chrome.
- `testkit/e2e.py` builds the web app into a temporary folder (never `web/dist`) and serves
  it with the API on one event loop in a thread. Every input to a prompt is pinned so the
  recordings stay valid: metadata, search indexes, conversations and caches in memory
  (seeded from the stack, indexes built before the first question), and a fixed "today".
- New or changed journey questions need recordings: `make record` records them with the
  other phase tests (live model, costs money).

## Affected tests

`scripts/affected_tests.py` compares the working tree (plus untracked files) with `BASE`
(default: the merge base with `origin/main`, else `HEAD`) and follows the import graph from
every changed module to the test files that import it, directly or transitively. Tests that
scan the whole repository run on any Python change. Changes to dependencies, settings, env
files, config, test plugins, infra or CI run everything; documentation and `web/` run
nothing (the web app has its own tests). With no git history, everything runs.

## CI

`.github/workflows/ci.yml` runs on every pull request and push to main: T0, then T1 + T2
(affected tests on a pull request, everything on main), then T3 when the change reaches an
integration test, then the release gate (`make release-gate`, P10.7: evals replayed on their
recordings, held to `evals/gates.yaml`). `.github/workflows/nightly.yml` runs every tier on
everything at 02:00 IST, the release gate, and live evals and the live release gate when the
`LLM_API_KEY` secret is set. The T3 jobs need ClickHouse and Postgres, which run natively on
macOS since 2026-12-08: they have no Linux setup on the CI runners yet (backlog E14).
