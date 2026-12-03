# harness.evals

Golden question sets per engine and lane, the eval runner (oracle, replay, record, live),
scoring and reports against the baseline of the system being replaced. Trajectory checks for
agents come in P9.8, release gates in P10.7.

**Delivered in:** P3.12, P5, P9.8, P10.7

## Public interface

Other modules import only `harness.evals` (names re-exported from `__init__.py`), never its
submodules.

- `load_golden_set(path) -> GoldenSet`: cases checked on load (unique ids; an answered case
  has `sql` and `ir`; a follow-up has `delta` and earlier turns; a clarify case has its
  question back). `GoldenSet.sample(n)` takes `n` cases spread across the set.
- `oracle_responders(golden)`: the oracle model, scripted answers by purpose (router, IR
  generation, delta, composer) taken from the set itself.
- `EvalRunner(pipeline, usage, reference, principal, clock, *, max_cost).run(golden, mode)
  -> EvalRun`: every case in a new conversation (earlier turns first), caches off, scored
  case by case; tokens, calls and cost from the usage totals; stops at `max_cost` in live
  and record mode.
- `compare_rows(got, want, *, ordered)`, `normalise(value)`: execution accuracy.
- `summarise_run(run) -> Summary`, `load_baseline(path)`, `markdown(run, summary, baseline)`,
  `write_report(...)`.

The command line and its wiring to the app are in `app/evals.py`; the data, how to run it and
the Phase 3 gate are in [evals/README.md](../../evals/README.md).

## Tests

- `tests/unit/evals`: validation, scoring, the oracle, reports, and the runner on fakes
  (correct, wrong rows, wrong outcome, a follow-up, the cost cap).
- `tests/phase/p3/test_golden_set.py` (T4): golden set v1 on the oracle against the stack must
  be fully correct; a recorded set must replay to its recorded accuracy.
- `tests/evals/test_golden_live.py` (T5): the quick sample on the live model.
