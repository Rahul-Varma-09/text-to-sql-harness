# Evals

Golden question sets and their reports. The code is `harness.evals` (scoring, the runner, the
oracle) and `app/evals.py` (the command line); this folder is the data.

| Path | What |
|---|---|
| `golden/clickhouse_v1.yaml` | Golden set v1 (P3.12): 110 questions over the ClickHouse seed, 95 with rows and 15 that must not get rows (clarify, out of scope, refused, not available yet, cannot answer) |
| `golden/clickhouse_v1.recorded.json` | Written by `make eval-record`: which models answered, which cases, how many correct; lets replay run for free |
| `baselines/architecture1.yaml` | The Phase 3 gate's baseline: Architecture 1's accuracy, tokens and cost per answer on the same questions, filled in by hand |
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
