# harness.evals

Golden question sets per engine and lane, the eval runner (oracle, replay, record, live),
scoring and reports against the baseline of the system being replaced; the agents' golden set
with trajectory checks and cost per answer (P9.8); release gates on a run's reports (P10.7).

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

Agents (P9.8):

- `load_agent_set(path) -> AgentSet`: agent cases checked on load (`ag-NNN` ids, unique; a
  Growth Advisor case names its domain, only a Metadata Steward case names a kind).
  `AgentSet.sample(n)` takes every agent's first case, then every n-th of the rest;
  `only(ids)` picks cases.
- `Recording` / `RecordedCall`, `recording_path(dir, case_id)`: every model call of one run,
  by purpose; an agent turn also names what it answers (`after_of`: first turn, a tool's
  result, a stop, a retry).
- `ReplayClient(recording, clock)`, `RecordingClient(inner, clock)`, `SwitchingLlm`: serve a
  recording back (a call out of turn raises `TrajectoryMismatchError`), or keep what the live
  model said. Replayed calls are billed nothing but costed at list price from the recorded
  model and tokens.
- `check_run(case, answer, budget, *, unchanged) -> tuple[Check, ...]`: status, every tool
  call allowed or held, steps and tokens within the AGENT_* budget, the lane, tools called in
  order, tools never called, the answer's own check (a growth suggestion carries a test
  design), words mentioned, the fewest items, the catalog unchanged.
- `AgentEvalRunner(ask, llm, live, usage, clock, *, budgets, recordings, snapshot,
  max_cost).run(cases, mode) -> AgentEvalRun`: replay, record or live; a case without a
  recording (or recorded for another task) is skipped in replay; a crash fails its case.
- `summarise_agent_run(run) -> AgentSummary` (passed, by agent and check, over budget, cost
  per answer and by agent), `agent_markdown(...)`, `write_agent_report(...)`.

Release gates (P10.7):

- `load_gates(path) -> ReleaseGates`: `evals/gates.yaml`, a `GoldenGate` and an `AgentGate`
  per mode (`replay`, `live`); a malformed file is a `GateError`.
- `gate_golden(suite, summary, gate, *, recorded_correct)` and `gate_agents(suite, summary,
  gate)` -> `GateCheck`s: cases ran, accuracy or pass rate, drop from the recording, skipped
  at the cost cap, tokens and cost per answer, template fallbacks, over budget.
  `missing_report(suite)` is the failing check for a suite without a report.
- `GateVerdict(mode, checks)`: `.passed` (only with at least one check, all passing),
  `.failures`; `gate_markdown(verdict, reports)` is the table CI shows.

Skill scores (P9.1's promotion gate):

- `CaseResult.purposes`: the pipeline stages that called the model on the case's own
  question (not its earlier turns).
- `score_skills(cases, {purpose: skill}) -> tuple[SkillScore, ...]`: each skill version
  scored on the cases that called its stage (`accuracy`, `cases`); `EvalRun.skills` holds
  them and the report has "By skill version".
- `unscorable(mode, *, sampled, skipped, stopped)`: why a run's scores can't be kept (the
  oracle, a sample, a run cut short), or None.
- `record_skill_scores(registry, scores, *, run)`: keeps them with
  `SkillRegistry.record_eval` as `EVAL_ACTOR`, refusing them all when a version isn't
  registered or was registered with other content (hash). `app/skill_scores.py` (`make
  skill-scores REPORT=...`) does it from a report, for another environment's registry.

Run history (P10.8, the Evals page):

- `ReportHistory(directory).runs() -> list[RunListing]`: every report in the folder, newest
  first, golden or agents, each with the run before it of the same set and mode and how many
  cases `regressed` or were `fixed` since; `.run(id) -> RunDetail` adds the summary, every case
  (`CaseRow`), the `CaseChange`s and the skill scores. An unknown id is `NotFoundError`; a file
  that isn't a report is left out; parsed files are kept until they change.
- `parse_report(id, data)` and `compare(before, after)` are the two steps, for tests.

The command lines and their wiring to the app are in `app/evals.py` and `app/agent_evals.py`; the data, how to run it and
the Phase 3 gate are in [evals/README.md](../../evals/README.md).

## Tests

- `tests/unit/evals`: validation, scoring, the oracle, reports, and the runner on fakes
  (correct, wrong rows, wrong outcome, a follow-up, the cost cap).
- `tests/phase/p3/test_golden_set.py` (T4): golden set v1 on the oracle against the stack must
  be fully correct; a recorded set must replay to its recorded accuracy.
- `tests/evals/test_golden_live.py` (T5): the quick sample on the live model.
- `tests/unit/evals/test_agent_evals.py`: the agent set, replay and recording clients, every
  check, the runner (record then replay, skips, crashes, the cost cap) and the report.
- `tests/unit/evals/test_release_gate.py`: a build at the recorded numbers passes; a regressed
  one (accuracy, one answer fewer than the recording, no recording, tokens, an agent failing
  or over budget, a missing report) is blocked, and `python -m app.release_gate` exits 1.
- `tests/phase/p9/test_agent_replay.py` (T4): agents v1 replayed against the stack: every
  case passes, none over budget (the Phase 9 exit gate).
- `tests/evals/test_agent_live.py` (T5): the agents' sample on the live model; no run over
  budget, no answer failing its check, the catalog unchanged.
