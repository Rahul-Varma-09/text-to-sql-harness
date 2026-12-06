# harness.forecast

Series builder, `ForecastModel` port and model set, rolling-origin backtests, hierarchical reconciliation, the publish gate against seasonal-naive, scenarios and explanations.

**Delivered in:** P8.1 (series builder), P8.2 (model set); P8.3–P8.7 follow.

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
