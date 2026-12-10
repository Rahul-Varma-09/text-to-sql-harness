# Evals

Golden question sets and their reports. The code is `harness.evals` (scoring, the runner, the
oracle) and `app/evals.py` / `app/agent_evals.py` (the command lines); this folder is the data.

| Path | What |
|---|---|
| `golden/clickhouse_v1.yaml` | Golden set v1 (P3.12): 110 questions over the ClickHouse seed, 95 with rows and 15 that must not get rows (clarify, out of scope, refused, not available yet, cannot answer) |
| `golden/clickhouse_v1.recorded.json` | Written by `make eval-record`: which models answered, which cases, how many correct; lets replay run for free |
| `golden/agents_v1.yaml` | Agents v1 (P9.8): Analyst (L3, asked in chat), Growth Advisor and Metadata Steward cases, each with the trajectory a good run has |
| `golden/agents_v1.recorded/<case>.json` | Every model call of one case's run, for free replay; hand-written until `make agent-eval-record` replaces them |
| `baselines/architecture1.yaml` | The Phase 3 gate's baseline: Architecture 1's accuracy, tokens and cost per answer on the same questions, filled in by hand |
| `gates.yaml` | Release gates (P10.7): what the golden set and the agents must reach, on the recordings (`replay`) and on the live quick samples (`live`) |
| `reports/` | One `.md` and one `.json` per run: `<set>-<mode>-<time>` |

## Running

```bash
make eval-oracle
```

The oracle answers every model call with the case's own intended query: free, and it must
score 100%. It proves the pipeline (retrieval, planner, Cube, validator, execution) and every
hand-written reference query agree, so a live model's misses are the model's own. Runs on
every `make test-phase P=3`.

```bash
make eval-smoke
```

```bash
make eval
```

The live model: the quick sample (`EVAL_SAMPLE`, 30 cases spread across every section) or the
whole set. Costs money; a run stops before the case that would start past `EVAL_MAX_COST`.

```bash
make eval-record
```

```bash
make eval-replay
```

Record once (live, costs money), then replay as often as needed, free: the same answers, the
same accuracy (the phase test checks it reproduces exactly) and the real token counts.

All targets use the stack (`ENV_FILE=.env.integration` by default; `make infra-up`,
`make infra-seed`). An eval run writes nothing the app shares: its conversations and both
caches stay in its own process, so a shared Redis never serves the oracle's scripted answers.

## Agents (P9.8)

```bash
make agent-eval-replay
```

```bash
make agent-eval
```

```bash
make agent-eval-record
```

Replay serves each case's recording back: free, and the Phase 9 exit gate (every case passes,
no run over its step or token budget). The agent's prompts carry ids that change per run, so a
recording is matched by purpose and by what each turn answers (a tool's result, a stop), not
by the request; a run that calls a different tool fails as a mismatch. `make agent-eval` runs
the live sample (`EVAL_AGENT_SAMPLE`: every agent's first case, then every n-th),
`make agent-eval-record` the whole set live, writing new recordings; both stop at
`EVAL_MAX_COST`.

Each case is held to: its status, every tool call allowed or held, its AGENT_* step and token
budget (one wrap-up turn after a stop), and what its `expect` names (lane, tools in order,
tools never called, words, fewest items, the catalog unchanged). A Growth Advisor answer is
also held to its own check: no suggestion without a complete test design. The report gives
tokens and cost per answer (list price, replayed calls included) per agent, and flags
hand-written recordings.

## Scoring

**Execution accuracy.** An answered case is correct when the turn is answered and its rows
equal the reference query's rows:
- compared as a set, or in order for a top N (`ordered: true`);
- numbers to 4 decimals, a midnight datetime equal to its date, NULL to NULL.

A case without rows is correct when the turn ends as the case says. The router's lane is
scored separately: a follow-up answered as a new question can still be right.

**Per answer:** tokens (input + output, every model call of the question), model calls, cost
(live calls only, from `config/llm_prices.toml`), latency, and whether the answer fell back to
the template. Caches are off for every question, so these are true costs.

## The Phase 3 exit gate

"Golden set v1 runs, and its accuracy and tokens per answer are recorded against today's
Architecture 1 app as the baseline."

1. Run the same 110 questions through Architecture 1, score them the same way, and fill in
   `baselines/architecture1.yaml`.
2. Run `make eval` (or `make eval-record`).
3. The report's "Against the baseline" table is the record: accuracy, tokens per answer and
   cost per answer, side by side, with the change.

## Adding cases

Each case has an id (`ch-NNN`), the question as a user would type it, the expected `outcome`
and `lane`, and `tags`. An answered case also has:
- `ir`: the query a correct model writes;
- `sql`: a reference query written by hand on ClickHouse, following Cube's semantics. The
  header of the golden file lists them: FINAL, LEFT JOIN from the entity that reaches the
  others, `not_equals` keeping NULLs, fan-out counted once per key.

A follow-up (`lane: L0`) also has `before` (the earlier turns) and `delta`. Run
`make eval-oracle` after adding: a new case that fails there has a wrong reference query or
found a bug.

## Release gates (P10.7)

```bash
make release-gate
```

```bash
make release-gate-live
```

The golden set and the agents' cases replayed on their recordings (free), or their quick
samples on the live model (costs money), then checked against `gates.yaml`. Each run writes to
its own `.cache/gate/<time>/`; exit 1 blocks the build. CI runs the replay gate after T3, the
nightly runs both. A replay that misses its recordings fails: the prompts changed, so either
fix the regression or, when the change is intended, re-record (`make eval-record`,
`make agent-eval-record`) and commit the recordings with the change. The whole release, canary
and rollback procedure is in [docs/runbook/release.md](../docs/runbook/release.md).

## The Evals page (P10.8)

The web app's **Evals** page (analysts and admins) lists every report in `EVAL_REPORT_DIR`,
golden-set and agent runs, newest first (`GET <ROUTE_EVALS>/runs`, `harness.evals.ReportHistory`).
Each run is compared with the run before it of the same set and mode: a case correct then and
wrong now **regressed**, one wrong then and correct now was **fixed**. A run's page
(`GET <ROUTE_EVALS>/runs/<id>`) shows its numbers, the changed cases with why (the reason now
for a regression, before for a fix), its skill scores, and every case, filterable to the wrong
ones. Only reports written into `EVAL_REPORT_DIR` appear: the release gate's own folders under
`.cache/gate/` don't. What the model calls cost is on Admin › Costs (`GET <ROUTE_ADMIN>/costs`).
