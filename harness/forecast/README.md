# harness.forecast

Series builder, `ForecastModel` port and model set, rolling-origin backtests, hierarchical reconciliation, the publish gate against seasonal-naive, scenarios and explanations.

**Delivered in:** P8.1 (series builder), P8.2 (model set), P8.3 (backtests and selection), P8.4 (reconciliation), P8.5 (publish gate and intervals), P8.6 (scenarios), P8.7 (explanations), P8.8 (stored runs, schedule, API and UI: `app/routers/forecasts.py`, `web/src/features/forecasts`).

## Public interface

Other modules import only `harness.forecast` (names re-exported from `__init__.py`), never its submodules.

- `SeriesBuilder(specs, version, runner, today=, max_rows=, max_series=, tolerance=, tracer=)`
  (`Container.series_builder`): `build(model) -> [SeriesSet]`, `build_one(spec, model)`,
  `spec(id)`. One span `forecast.series` per spec (`t2s.forecast.series_id`, `.status`, `.nodes`).
- `load_series(path) -> (version, specs)`, `SeriesSpec` (`query(level)`, `levels`),
  `fit(spec, model, max_rows=)` (what stops it building), `ForecastError`.
- The result: `SeriesSet` (`node(key)`, `children(key)`, `level(n)`), `SeriesNode` (`key`,
  `parent`, `values`, `first`, `last`, `gaps`, `short`, `history`, `label`), `NodeKey`.
- The math alone: `assemble(spec, level, keys, rows, buckets, additive=) -> Level`,
  `incoherence(parents, children)`.
- `ModelSet(models, levels=, simulations=, seed=)` (`Container.forecast_models`):
  `run(history, season=, horizon=) -> ModelRun` (`forecasts`, `skipped` with reasons, `filled`).
  `build_models(names, ModelOptions)`; the models `SeasonalNaive`, `Ets`, `Arima(max_order)`,
  `GradientBoosting(rounds, depth, learning_rate)`; the port `ForecastModel` (`name`,
  `fit(history, season=) -> Fitted`) and `Fitted` (`path(shocks)`, `forecast(horizon, ...)`);
  results `Forecast` (`family`, `label`, `season`, `point`, `intervals`, `residual_sd`,
  `params`, `notes`, `interval(level)`) and `Interval`; `prepare`, `effective_season`,
  `least_squares`, `NotEnoughHistoryError`.
- `Backtester(models, folds=, min_train=, horizon_days=, tracer=)` (`Container.backtester`):
  `select(history, season=, horizon=, short=) -> Selection` (`chosen`, `backtested`, `folds`,
  `test_horizon`, ranked `scores` of `ModelScore` with per-fold `FoldScore`s, `forecast`,
  `baseline`, `notes`), `run(SeriesSet) -> SetForecast` (`periods`, `horizon`, a
  `NodeForecast` per node); one span `forecast.backtest` per set. `horizon_periods`,
  `origins`, `mase_scale`, `BASELINE`.
- `Reconciler(method, tracer=)` (`Container.reconciler`): `reconcile(SetForecast) ->
  ReconciledSet` (`method`, a `ReconciledNode` per node with `base`, coherent `point`,
  shifted `intervals`, `weight`, `adjustment`, `fixed_at_zero`; `incoherence_before`,
  `incoherence_after`, `notes`); one span `forecast.reconcile`. The maths alone:
  `reconcile_step(base, weights)` and `gap(values)`.
- `Publisher(reconciler, clock, margin=, levels=, tracer=)` (`Container.publisher`):
  `gate(SetForecast) -> (gated set, decisions)`, `publish(SetForecast, spec) ->
  PublishedForecast` (`published_at`, `periods`, `levels`, `reconcile_method`, `flagged`, a
  `PublishedNode` per node: `model`, `label_model`, `fallback`, `reason`, `point`,
  `intervals`, `mase`, `baseline_mase`, `rmse`, `coverage`, `folds`, `widen`,
  `intervals_from`, `adjustment`); one span `forecast.publish`. `decide(selection, margin)
  -> GateDecision`, `widen(forecast, rmse, levels, nonnegative=)`, `backtest_rmse`.
- `ForecastPipeline(builder, backtester, publisher)` (`Container.forecaster`):
  `run(model) -> [PublishedForecast]`, `run_one(spec, model)`: build, backtest, gate,
  reconcile, publish; `run_full(spec, model) -> ForecastRun` (`built`, `selected`,
  `published`) keeps every stage for scenarios. `Publisher.publish(..., force=)` publishes a
  named model for given nodes past the gate; `Backtester.forecast_with(name, history, ...)`.
- `ScenarioRunner(backtester, publisher, max_adjustments=, tracer=)` (`Container.scenarios`):
  `run(ForecastRun, Scenario) -> ScenarioResult` (the scenario's `published` forecast and a
  `NodeDelta` per series: `base`, `scenario`, `delta` per period, `total_delta`, `change`,
  `model`, `base_model`; `moved`, `notes`); one span `forecast.scenario`. `Scenario`
  (`name`, `adjustments`), `Adjustment`, `ScenarioError`.
- `ForecastExplainer(llm, skill, max_tokens=, repair_max=, grouping=, currency=, cache=,
  cache_ttl_s=)` (`Container.forecast_explainer`): `explain(published, key, recent=, model=)
  -> ForecastExplanation` (`headline`, `outlook`, `range`, `basis`, `caveats`, `fallback`,
  `rejected`, `attempts`), `explain_run(run, key)`, `fact_sheet(...)`. `states_interval`,
  `recent_actuals`, `build_explanation_sheet`, `EXPLAINER_SKILL`.
- `ForecastService(pipeline, store, scenarios, explainer, model)` (`Container.forecast_service`):
  `run()`, `run_one(spec_id)` (build, backtest, publish and keep the run in the `ForecastStore`),
  `latest(spec_id)`, `require(spec_id)`, `catalog() -> [CatalogEntry]`, `scenario(spec_id,
  scenario)`, `explain(spec_id, key)`, `for_query(ir) -> ForecastBlock | None`. `match_series(spec,
  ir)`. The store port (`ForecastStore`, `StoredForecast`, `ForecastSummary`) lives in
  `harness.core`.
- The port `SeriesRunner` (`run(ir) -> SeriesRows`: `keys`, `result`). In the app,
  `app/forecast.py` (`ForecastQueries`) plans, compiles, validates (EXPLAIN) and executes like
  chat does, as the service principal `forecast-runner` under `FORECAST_DB_ROLE`.

## Series (P8.1)

**What is forecast** is declared in `FORECAST_SERIES_FILE` (shipped: `forecast/series.yaml`,
weekly revenue and orders by state and city, monthly revenue):

```yaml
- id: weekly-revenue
  title: Weekly revenue
  domain: sales
  metric: orders.revenue                         # must be certified
  time: orders.order_date
  granularity: week
  lookback: 104                                  # complete periods; the current one never
  season: 52                                     # periods per cycle (for the models)
  hierarchy: [customers.state, customers.city]   # coarse to fine, at most 3; optional
  min_history: 8                                 # optional; fewer periods from first data: short
  filters: []                                    # optional QueryIR filters, at every level
```

Loading refuses bad YAML, unknown fields, a dimension twice in the hierarchy, the time
dimension as a level, a lookback shorter than `min_history`, and an id used twice. The
version is `v<file version>@<content hash>`; a set records `<id>@<version>`.

**What gets skipped** (`status: skipped`, with the reasons in `notes`): a metric that isn't
**certified** (forecasts go to people who act on them; its Domain Head certifies it first), a
hierarchy over anything but a **sum or count** (children of an average don't add up, so they
couldn't be reconciled), a time dimension as a level, and anything the semantic layer no
longer accepts (`validate_ir`).

**The hierarchy.** Level 0 is the total; level *k* is grouped by the first *k* dimensions. A
node's key is its **whole path** (`((customers.state, "KA"), (customers.city, "Mysuru"))`),
so each child has one parent and a city name used in two states is two nodes. A row with an
unset dimension is a child of its own ("city not set"), so the children still add up.

**One query per level** (metric by the level's dimensions and the time grain), so no level
depends on a deeper one being complete. A level cut at the row cap, or one that would take
the set past `FORECAST_MAX_SERIES` nodes, or whose query fails, is left out **with every
deeper level**: the set is `partial` (the total alone failing: `failed`). Half the cities
would be worse than none.

**Periods and gaps.** `periods` are the starts of the `lookback` complete periods, oldest
first. A node starts at its **first** period with data: before it, values are None (it
didn't exist yet, not zero). After it, a period with no row is a **gap**: 0 for a sum or
count (nothing happened), None otherwise (unknown); `gaps` lists them either way, and `last`
is the last period with data. A node with fewer than `min_history` periods from its first
is **short**: the models (P8.2) give it the baseline. Rows with no date are left out and
counted (`undated_rows`). No data at all: `empty`.

**Coherence.** Each level is checked against the one above: `incoherence` is the largest
relative gap between a parent and the sum of its children in any period (None counts as 0).
Above `FORECAST_COHERENCE_TOLERANCE` it is noted: the levels disagree, and reconciliation
(P8.4) will move the numbers.

**On the seed warehouse** (through Cube, with the two metrics certified in memory): weekly
revenue and orders build 104 periods with 1 total, 5 states and 41 cities, adding up exactly
(incoherence 0); the data starts 48 weeks back, so 2 cities are short, and monthly revenue
(11 months of data against `min_history` 12) is short at the total. A yearly season (52, 12)
needs more history than the seed has; the models fall back where it is missing.

## Models (P8.2)

Every model sits behind the `ForecastModel` port: `fit(history, season=)` returns a `Fitted`
model, or raises `NotEnoughHistoryError` with what it needs. A fitted model implements one
method, `path(shocks)`: the next values when each period's surprise is the given shock. The
rest is shared:

- **Point forecast**: the path with no surprises.
- **Intervals** (`FORECAST_INTERVALS`, e.g. 80 and 95): `FORECAST_SIMULATIONS` paths, each
  drawing its shocks from the model's centred one-step residuals with a generator seeded by
  `FORECAST_SEED`; the bounds are percentiles of the simulated values per period. Shocks
  feed back through the model, so intervals widen the way the model implies (a random walk
  like the square root of the horizon, a seasonal naive once per season). Same history, same
  intervals.
- **Floor**: a history that is never negative (revenue, counts) is never forecast below 0.
- **Season**: used only with at least two whole cycles of history; otherwise the model runs
  without it and notes why.
- **Gaps** (None) are filled by linear interpolation first, and counted.

| Model | What it does | Needs |
| --- | --- | --- |
| `seasonal_naive` | The same period one season ago (naive: the last value). The baseline P8.5 publishes when nothing beats it. | one season + 1 |
| `ets` | Additive Holt-Winters in error-correction form: trend none, additive or damped; season none or additive. Smoothing parameters on a grid by squared error; the form by AIC. | 4 periods, two seasons |
| `arima` | Seasonal difference when the first differences still correlate ≥ 0.3 at the season; a further difference when the series still correlates ≥ 0.8 with its last value; ARMA(p, q) up to `FORECAST_ARIMA_MAX_ORDER` by Hannan-Rissanen, chosen by AIC among stationary, invertible fits. | 12 periods after differencing |
| `gbm` | Gradient-boosted regression trees (`FORECAST_GBM_ROUNDS`, `_DEPTH`, `_LEARNING_RATE`; histogram splits, min 3 per leaf) on lags 1-3, one season back and the position in the season, fitted to the series minus its least-squares line; forecasts recursively. In-sample residuals flatter its intervals; P8.3's backtests measure its real error. | 12 periods past its longest lag |

`FORECAST_MODELS` chooses and orders the set. Everything is plain Python (no numerical
libraries): on synthetic series of ~110 points all four run in under 0.1 s together, and each
recovers the planted shape (ETS picks the right form; ARIMA differences a walk and a
repeating season; every model's error over 14 periods stays within 1-2.5% where the data
has a clear trend and season). A library-backed model can sit behind the same port later.

On the seed warehouse, weekly revenue's 45 forecastable nodes run all four models in about
2 s; with 48 weeks of data the yearly season (52) isn't used, and every forecast says so.

## Backtests and selection (P8.3)

**Horizon**: `FORECAST_HORIZON_DAYS` in whole periods of the series (90 days: 13 weeks,
3 months, 1 quarter).

**Folds**: `FORECAST_BACKTEST_FOLDS` rolling origins. The latest ends at the last period; each
earlier one starts a whole horizon before the next, so test windows don't overlap. On a
short history the origins move closer (down to one period apart), then there are fewer
folds; every fold trains on at least `FORECAST_BACKTEST_MIN_TRAIN` periods, and when even one
full horizon doesn't fit, the folds test a shorter one (noted).

**Errors** per fold: MAE, RMSE, **MASE** (MAE over the training window's own one-step
seasonal-naive error: below 1 beats copying last season one step ahead; comparable across
series of any size) and **coverage** (share of actuals inside each interval). Gaps in the
actuals aren't scored.

**Selection**: a model must complete every fold to be ranked; one that can't fit the
earliest, shortest window is left out with the reason. Lowest mean MASE wins; a tie goes to
the model listed first in `FORECAST_MODELS`. The winner and the baseline are refitted on the
whole history: `forecast` is kept, `baseline` is what the publish gate (P8.5) falls back to.
Short series and histories too short for a fold get the baseline without a backtest.

`run(SeriesSet)` does this for every node and adds the forecast periods' start dates.

**On the seed** (`tests/phase/p8/test_nightly_backtest.py`, nightly T4, the two metrics certified in
memory): both weekly totals get 4 folds of 13 weeks. Weekly revenue picks ETS (MASE 0.87
against the baseline's 1.06; its 80% and 95% intervals cover 87% and 94% of actuals); weekly
orders picks ARIMA (1.00 against 1.12). Most city series are small and noisy, and the
baseline wins about three quarters of them. Gradient boosting's intervals cover only about
half the actuals at 80%: P8.5 should widen intervals by backtest error. Monthly revenue
(11 months) is short and keeps the baseline.

`FORECAST_BACKTEST_MIN_TRAIN` is 16: at 12 the earliest weekly fold trained on 14 weeks,
too few for gradient boosting (15), which then could never be ranked.

## Reconciliation (P8.4)

Forecasts made node by node don't add up. `FORECAST_RECONCILE_METHOD` makes every parent
equal the sum of its children by **weighted least squares**: the coherent numbers closest to
the forecasts, where moving node *i* by *d* costs d²/wᵢ (MinT with diagonal weights). On a
tree it is exact in two passes, nothing inverted:

1. **Up**: a node's estimate of its total fuses its own forecast with its children's summed
   estimates, each weighted by the inverse of its variance.
2. **Down**: the root keeps its estimate; each parent's value is split among its children,
   each moving by its share of their variance times the gap. Tight forecasts barely move.

| Method | Weight wᵢ |
| --- | --- |
| `wls_var` (default) | the chosen model's backtest MSE (mean fold RMSE²); residual variance for a node that wasn't backtested |
| `structural` | bottom-level series under the node |
| `ols` | 1 |
| `bottom_up` | the bottom level is fixed; parents are the sums |

A node with no data is a fixed 0. When the series can't go negative, a node pushed below 0 is
held at 0 and the period solved again until none is (`fixed_at_zero`). Intervals keep their
width and move with the point; P8.5 widens them from backtest error.

**On the seed** (nightly T4): weekly revenue's levels disagree by up to 93% before and 0
after; the total moves 7% (105,533 to 97,995 for the first week), states a median 35%. The
cities move most and 12 are held at 0: the seed has about 4 orders a week across 41 cities,
so most city-weeks are 0 and a city forecast that copies last week overstates the sum. City
level needs intermittent-demand models (backlog G9).

## Publish gate and intervals (P8.5)

**The gate**, per node: the backtest winner publishes only if its mean MASE is at most the
baseline's × (1 − `FORECAST_PUBLISH_MARGIN`) (0.05). Otherwise the **baseline publishes,
flagged**, with the reason: "no model beat the baseline in backtests", "<model> beat the
baseline by less than 5%", "a short series" or "too little history to backtest".

**Intervals** at the `FORECAST_INTERVALS` levels. Each published forecast's intervals are
widened by its backtest RMSE over its in-sample residual spread (`widen`; never narrowed),
because in-sample residuals flatter a model that overfits. A model with no in-sample error
gets ±z·RMSE instead (`intervals_from: backtest`). A forecast that wasn't backtested keeps
its own (`model`).

**Order**: build → backtest and select → **gate and widen** → reconcile → publish. The gate
runs first so that swapping a node to its baseline can't break the totals.

Each published node carries its backtest error: MASE (and the baseline's), RMSE in the
metric's units, fold count and the coverage its own intervals had before widening.

**On the seed** (nightly T4, Phase 8's exit gate): every series publishes with 80% and 95%
intervals and adds up. Weekly revenue's total publishes ETS (MASE 0.87 against the
baseline's 1.06; first week 97,995, 80% interval 23,578 to 182,213); weekly orders' total
publishes ARIMA. 34 of 47 revenue series publish the baseline, flagged, almost all cities:
28 had no model beat it, 6 were too short. Gradient boosting's intervals are widened 1.2 to
3 times. Monthly revenue publishes the baseline, flagged as a short series.

Published forecasts are returned, not yet stored, and nothing runs them on a schedule:
the forecast store, the `forecast` queue job on `FORECAST_SCHEDULE_CRON` and the API come
with the explorer (P8.8).

## Scenarios (P8.6)

A `Scenario` is a list of `Adjustment`s, each naming a series by its segment from the top of
the hierarchy (`{}` the total, `{customers.state: KA}`, `{customers.state: KA,
customers.city: Bengaluru}`) and optionally the periods it covers (`start`, `end`: period
start dates). At most `FORECAST_SCENARIO_MAX_ADJUSTMENTS`.

| Kind | What it does | How |
| --- | --- | --- |
| `scale` | × (1 + `value`) | applied to the published numbers |
| `shift` | + `value` per period | applied |
| `trend` | grows by `value` per period, compounding from `start` | applied |
| `exclude_history` | treats `start`–`end` of the series' history as missing (an outlier) | recomputed: model selected again |
| `model` | publishes `model`, fitted on the whole history, past the gate | recomputed |

**Recomputed** adjustments change what a model sees, so the whole set is gated and reconciled
again, from the stored run (`ForecastPipeline.run_full`): the warehouse isn't queried.
`exclude_history` applies to the series named only; name its parents to exclude the period
there too.

**Applied** adjustments change the published numbers coherently: the change is added to the
series and every series above it, and split among the series below by their share, so totals
still add up and siblings don't move ("Bengaluru +10%" raises Karnataka and the total by the
same amount and leaves Mysuru alone). Intervals move with the point. Adjustments apply in
order, recomputed ones first.

A scenario never changes the base run. Unknown dimensions, a segment that skips a level, a
series the forecast doesn't have, a date that doesn't start a period, an unknown model or too
many adjustments are refused (`ScenarioError`).

On the seed, scaling the largest state's weekly revenue by 10% takes about 1 ms and moves the
13-week total by 4.7%; forcing ARIMA on the total recomputes and re-reconciles all 47 series
in about 120 ms.

## Explanations (P8.7)

One published forecast explained by the small model with the `forecast-explainer` skill
(`skills/forecast-explainer/SKILL.md`, pinned in `SKILLS_PINNED`), as JSON: `headline`,
`outlook`, `range`, `basis`, `caveats`.

**The fact sheet** gives the series and horizon (with dates), the published model in plain
words, why it was published (its backtest MASE against the baseline's and how much lower, or
the flag and its reason), the typical backtest error, the forecast and every interval for the
first and last period, the horizon's total against the same stretch just past (the
comparison computed here, never by the model), the interval widening and reconciliation's
move, and the caveats. Numbers are formatted as answers write them.

**Two checks**, then one repair turn (`FORECAST_EXPLAIN_REPAIR_MAX`), then the template:

- every number written must be on the sheet (rounding allowed);
- the `range` must state one of the interval levels and two of the sheet's interval bounds:
  **an explanation never leaves out the interval**.

A failed call or a malformed answer falls back to the template too, which states the
interval for the first and last period. Model-written explanations are cached for
`FORECAST_EXPLAIN_CACHE_TTL_S` under a hash of the skill and the sheet.

The replay test runs two hand-written recordings (the ETS total and a flagged city); `make
record` replaces them with the live model's.

## Stored runs, schedule, API and chat (P8.8)

**Runs are stored.** `ForecastService.run_one` keeps the whole `ForecastRun` (built series,
selections, the published forecast) as one document in the `ForecastStore` port
(`StoreBundle.forecasts`: in memory, or the Postgres table `forecasts`, migration
`0008_forecasts`). Runs are never changed; each spec's latest is what everyone sees, older ones
stay for comparing forecasts with what happened. Scenarios and explanations work from the
stored run, so they never query the warehouse.

**Schedule.** Beat runs `t2s.forecast.run` on the `forecast` queue at `FORECAST_SCHEDULE_CRON`
(weekly, Monday 04:00 in `.env.example`; empty in `.env.test`); admins can also `POST
<ROUTE_FORECASTS>/run`.

**API** at `ROUTE_FORECASTS`: `GET` (the catalog: every spec, its latest run or why there is
none), `GET /{spec}` (the published forecast with each series' history), `POST
/{spec}/scenarios` (analysts, Domain Heads, admins), `POST /{spec}/explanation` (`{segment}`),
`POST /run` (admins).

**Chat.** The ask pipeline takes a `ForecastLookup` (harness.query); after an answer it asks
`for_query` with the turn's IR. A single-metric trend over a spec's time dimension at its grain,
filtered only by equality down the hierarchy from the top, gets that series' published forecast
as a `forecast` event; the web app shows it as a forecast block under the answer. A lookup that
fails never touches the answer.

**UI** (`web/src/features/forecasts`): the Forecasts page picks a published forecast and a
series; a fan chart (history, the dashed forecast, nested interval bands, a scenario line) with
its table; the forecast, next-period range and horizon total; how it was chosen (model, MASE
against the baseline, typical miss, folds, coverage, widening, reconciliation; a flag and its
reason for the baseline); an explanation on demand; what-if scenarios for planners. When
nothing is published it says why per spec (e.g. the metric isn't certified).
