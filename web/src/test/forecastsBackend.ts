import { http, HttpResponse, type HttpHandler } from "msw";

import { createApiClient } from "../api";
import type { RuntimeConfig } from "../config";
import type {
  CatalogEntry,
  CatalogView,
  Explanation,
  ForecastBlockData,
  ForecastView,
  Interval,
  ScenarioView,
  Segment,
  SeriesView,
} from "../features/forecasts/api";

const STATE = "customers.state";
const CITY = "customers.city";
const T0 = "2026-12-07T04:00:00Z";
const WEEKS = 4;
const PERIODS = ["2026-12-07", "2026-12-14", "2026-12-21", "2026-12-28"];
const HISTORY_PERIODS = Array.from({ length: 30 }, (_, i) => {
  const d = new Date(Date.UTC(2026, 4, 4) + i * 7 * 86_400_000);
  return d.toISOString().slice(0, 10);
});

function bands(point: number[], half: number): Interval[] {
  return [80, 95].map((level) => ({
    level,
    lower: point.map((p, h) => Math.max(0, p - half * (level === 80 ? 1 : 1.5) * (1 + h * 0.1))),
    upper: point.map((p, h) => p + half * (level === 80 ? 1 : 1.5) * (1 + h * 0.1)),
  }));
}

function series(segment: Segment, label: string, base: number, extra: Partial<SeriesView> = {}): SeriesView {
  const point = Array.from({ length: WEEKS }, (_, h) => base + h * 100);
  return {
    segment,
    label,
    level: Object.keys(segment).length,
    model: "ets",
    label_model: "ETS(A,N,N)",
    fallback: false,
    reason: "",
    history: HISTORY_PERIODS.map((_, i) => base * 0.9 + i * 30),
    point,
    intervals: bands(point, base * 0.1),
    mase: 0.87,
    baseline_mase: 1.06,
    rmse: base * 0.08,
    coverage: { "80": 0.87, "95": 0.94 },
    folds: 3,
    widen: 1.04,
    intervals_from: "widened",
    adjustment: 0.02,
    ...extra,
  };
}

export const WEEKLY: ForecastView = {
  spec_id: "weekly-revenue",
  title: "Weekly revenue",
  domain: "sales",
  metric: "orders.revenue",
  format: "currency",
  granularity: "week",
  hierarchy: [STATE, CITY],
  version: "weekly-revenue@v1@abc",
  status: "ok",
  published_at: T0,
  levels: [80, 95],
  reconcile_method: "wls_var",
  history_periods: HISTORY_PERIODS,
  periods: PERIODS,
  series: [
    series({}, "overall", 105000),
    series({ [STATE]: "KA" }, "state KA", 75000),
    series({ [STATE]: "KA", [CITY]: "Bengaluru" }, "state KA, city Bengaluru", 60000),
    series({ [STATE]: "KA", [CITY]: "Mysuru" }, "state KA, city Mysuru", 15000, {
      model: "seasonal_naive",
      label_model: "naive",
      fallback: true,
      reason: "no model beat the baseline in backtests",
      mase: 1,
      widen: 1,
    }),
  ],
  notes: ["1 of 4 series publish the baseline, flagged"],
  can_scenario: true,
};

function entry(spec_id: string, title: string, published: boolean, extra: Partial<CatalogEntry> = {}): CatalogEntry {
  return {
    spec_id,
    title,
    domain: "sales",
    metric: "orders.revenue",
    granularity: "week",
    hierarchy: [STATE, CITY],
    published: published ? { run_id: `run-${spec_id}`, spec_id, version: `${spec_id}@v1`, published_at: T0 } : null,
    status: published ? "ok" : "not_published",
    series: published ? 4 : 0,
    flagged: published ? 1 : 0,
    notes: [],
    ...extra,
  };
}

export const BLOCK: ForecastBlockData = {
  spec_id: "weekly-revenue",
  title: "Weekly revenue",
  metric: "orders.revenue",
  format: "currency",
  granularity: "week",
  version: "weekly-revenue@v1@abc",
  published_at: T0,
  segment: {},
  label: "overall",
  periods: PERIODS,
  point: WEEKLY.series[0]?.point ?? [],
  intervals: WEEKLY.series[0]?.intervals ?? [],
  model: "ets",
  label_model: "ETS(A,N,N)",
  fallback: false,
  reason: "",
  mase: 0.87,
  baseline_mase: 1.06,
  rmse: 8400,
  folds: 3,
};

const EXPLANATION: Explanation = {
  headline: "Weekly revenue is expected to hold steady at about ₹1,05,000 a week.",
  outlook: "The week of 7 Dec 2026 is forecast at ₹1,05,000.",
  range: "There is an 80% chance it lands between ₹94,500 and ₹1,15,500.",
  basis: "Exponential smoothing beat copying last season in backtests.",
  caveats: "",
  fallback: false,
};

export class FakeForecastsBackend {
  published = true;
  canRun = false;
  canScenario = true;
  runs = 0;
  explained: Segment[] = [];
  scenarios: Record<string, unknown>[] = [];

  constructor(private readonly config: RuntimeConfig) {}

  catalog(): CatalogView {
    return {
      items: [
        entry("weekly-revenue", "Weekly revenue", this.published),
        entry("weekly-orders", "Weekly orders", false, {
          status: this.published ? "not_published" : "skipped",
          notes: this.published ? [] : ["orders.order_count isn't certified; a sales Domain Head certifies it first"],
        }),
      ],
      can_run: this.canRun,
      can_scenario: this.canScenario,
    };
  }

  scenario(body: { name: string; adjustments: { kind: string; value?: number; segment: Segment }[] }): ScenarioView {
    const adj = body.adjustments[0];
    const factor = adj?.kind === "scale" ? (adj.value ?? 0) : 0;
    const touched = (s: SeriesView) =>
      Object.entries(adj?.segment ?? {}).every(([k, v]) => s.segment[k] === v) ||
      Object.keys(s.segment).length < Object.keys(adj?.segment ?? {}).length;
    return {
      name: body.name,
      periods: PERIODS,
      series: WEEKLY.series.map((s) => {
        const delta = touched(s) ? s.point.map((p) => p * factor) : s.point.map(() => 0);
        const total = delta.reduce((a, b) => a + b, 0);
        return {
          segment: s.segment,
          label: s.label,
          model: s.model,
          point: s.point.map((p, h) => p + (delta[h] ?? 0)),
          intervals: s.intervals,
          delta,
          total_delta: total,
          change: total ? factor : 0,
        };
      }),
      moved: 3,
      notes: [],
    };
  }

  handlers(): HttpHandler[] {
    const api = createApiClient(this.config);
    const at = (path = "") => `*${api.url("forecasts", path)}`;
    return [
      http.get(at(), () => HttpResponse.json(this.catalog())),
      http.post(at("run"), () => {
        this.runs += 1;
        this.published = true;
        return HttpResponse.json(this.catalog());
      }),
      http.get(at("weekly-revenue"), () =>
        this.published
          ? HttpResponse.json({ ...WEEKLY, can_scenario: this.canScenario })
          : HttpResponse.json({ detail: "weekly-revenue hasn't been published yet" }, { status: 404 }),
      ),
      http.post(at("weekly-revenue/explanation"), async ({ request }) => {
        this.explained.push(((await request.json()) as { segment: Segment }).segment);
        return HttpResponse.json(EXPLANATION);
      }),
      http.post(at("weekly-revenue/scenarios"), async ({ request }) => {
        const body = (await request.json()) as Parameters<FakeForecastsBackend["scenario"]>[0];
        this.scenarios.push(body);
        return HttpResponse.json(this.scenario(body));
      }),
    ];
  }
}
