/** Shapes of the forecasts API (app/routers/forecasts.py, harness.forecast). */

export type Granularity = "day" | "week" | "month" | "quarter" | "year";
export type MetricFormat = "number" | "currency" | "percent";
export type Segment = Record<string, string | number | boolean | null>;

export interface Interval {
  level: number;
  lower: number[];
  upper: number[];
}

export interface PublishedSummary {
  run_id: string;
  spec_id: string;
  version: string;
  published_at: string;
}

export interface CatalogEntry {
  spec_id: string;
  title: string;
  domain: string;
  metric: string;
  granularity: Granularity;
  hierarchy: string[];
  published: PublishedSummary | null;
  /** ok | partial | skipped | failed | empty, or not_published. */
  status: string;
  series: number;
  flagged: number;
  notes: string[];
}

export interface CatalogView {
  items: CatalogEntry[];
  can_run: boolean;
  can_scenario: boolean;
}

export interface SeriesView {
  segment: Segment;
  label: string;
  level: number;
  model: string;
  label_model: string;
  fallback: boolean;
  reason: string;
  history: (number | null)[];
  point: number[];
  intervals: Interval[];
  mase: number | null;
  baseline_mase: number | null;
  rmse: number | null;
  coverage: Record<string, number>;
  folds: number;
  widen: number;
  intervals_from: "model" | "widened" | "backtest";
  adjustment: number;
}

export interface ForecastView {
  spec_id: string;
  title: string;
  domain: string;
  metric: string;
  format: MetricFormat;
  granularity: Granularity;
  hierarchy: string[];
  version: string;
  status: string;
  published_at: string;
  levels: number[];
  reconcile_method: string;
  history_periods: string[];
  periods: string[];
  series: SeriesView[];
  notes: string[];
  can_scenario: boolean;
}

export type AdjustmentKind = "scale" | "shift" | "trend" | "exclude_history" | "model";

export interface Adjustment {
  kind: AdjustmentKind;
  segment: Segment;
  value?: number;
  model?: string;
  start?: string;
  end?: string;
}

export interface ScenarioSeries {
  segment: Segment;
  label: string;
  model: string;
  point: number[];
  intervals: Interval[];
  delta: number[];
  total_delta: number;
  change: number | null;
}

export interface ScenarioView {
  name: string;
  periods: string[];
  series: ScenarioSeries[];
  moved: number;
  notes: string[];
}

export interface Explanation {
  headline: string;
  outlook: string;
  range: string;
  basis: string;
  caveats: string;
  fallback: boolean;
}

/** The published forecast chat shows under an answer (harness.forecast.ForecastBlock). */
export interface ForecastBlockData {
  spec_id: string;
  title: string;
  metric: string;
  format: MetricFormat;
  granularity: Granularity;
  version: string;
  published_at: string;
  segment: Segment;
  label: string;
  periods: string[];
  point: number[];
  intervals: Interval[];
  model: string;
  label_model: string;
  fallback: boolean;
  reason: string;
  mase: number | null;
  baseline_mase: number | null;
  rmse: number | null;
  folds: number;
}

export const FORECASTS_KEY = ["forecasts"] as const;

/** Roles that may run scenarios (the API decides; this only hides the controls). */
export const PLANNERS = ["analyst", "domain_head", "admin"] as const;

export const MODEL_LABEL: Record<string, string> = {
  seasonal_naive: "Seasonal naive (baseline)",
  ets: "Exponential smoothing (ETS)",
  arima: "ARIMA",
  gbm: "Gradient-boosted trees",
  none: "No data",
};

export const STATUS_LABEL: Record<string, string> = {
  ok: "Published",
  partial: "Published, some levels left out",
  skipped: "Not forecast",
  failed: "Failed",
  empty: "No data",
  not_published: "Not published yet",
};

/** A series' identity in the page: its segment in hierarchy order. */
export function segmentId(segment: Segment, hierarchy: readonly string[]): string {
  return JSON.stringify(hierarchy.filter((d) => d in segment).map((d) => [d, segment[d]]));
}

export function sameSegment(a: Segment, b: Segment): boolean {
  const keys = Object.keys(a);
  return keys.length === Object.keys(b).length && keys.every((k) => a[k] === b[k]);
}
