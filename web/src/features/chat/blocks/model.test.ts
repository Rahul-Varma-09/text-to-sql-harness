import { describe, expect, it } from "vitest";

import type { ChartSpec, ResultField } from "../types";
import { chartJsConfig, chartJsRenderer } from "./charts/chartjs";
import { ChartModelError, chartModel } from "./charts/model";
import { ChartRendererRegistry, type ChartRenderer, type ChartTheme } from "./charts/registry";
import { cellText, fieldsFor, metricShort, metricText, periodLabel, toNumber } from "./format";

const F = { locale: "en-IN", currency: "INR" };

const field = (name: string, role: ResultField["role"], extra: Partial<ResultField> = {}): ResultField => ({
  name,
  label: name,
  role,
  format: "number",
  granularity: null,
  ...extra,
});

const spec = (overrides: Partial<ChartSpec>): ChartSpec => ({
  type: "bar",
  x: null,
  y: [],
  series: null,
  stacked: false,
  horizontal: false,
  reason: "",
  ...overrides,
});

describe("value formats", () => {
  it("reads metrics the way the answer writes them", () => {
    expect(metricText(600000, "currency", F)).toBe("₹6,00,000.00");
    expect(metricText("1234.5", "number", F)).toBe("1,234.5"); // decimals sent as text
    expect(metricText(12.5, "percent", F)).toBe("12.5%"); // already in percent
    expect(metricText(null, "number", F)).toBe("(no value)");
    expect(metricShort(625000, "currency", F)).toBe("₹6.3L");
    expect(metricShort(12345, "number", F)).toBe("12.3K");
  });

  it("labels time buckets by their granularity", () => {
    const start = "2026-11-03T00:00:00.000";
    expect(periodLabel(start, "day", "en-IN")).toBe("3 Nov 2026");
    expect(periodLabel(start, "week", "en-IN")).toBe("week of 3 Nov 2026");
    expect(periodLabel(start, "month", "en-IN")).toBe("Nov 2026");
    expect(periodLabel(start, "quarter", "en-IN")).toBe("Q4 2026");
    expect(periodLabel(start, "year", "en-IN")).toBe("2026");
    expect(periodLabel("not a date", "month", "en-IN")).toBe("not a date");
  });

  it("shows empty dimensions and booleans in words", () => {
    expect(cellText(null, field("c.city", "dimension"), F)).toBe("(no value)");
    expect(cellText("", field("c.city", "dimension"), F)).toBe("(no value)");
    expect(cellText(true, field("o.paid", "dimension"), F)).toBe("Yes");
    expect(toNumber("abc")).toBeNull();
  });

  it("falls back to column names when the API sent no fields", () => {
    const fields = fieldsFor([{ name: "a.x", native_type: "string" }, { name: "a.m", native_type: "number" }], [], ["a.m"]);
    expect(fields.map((f) => [f.label, f.role])).toEqual([["a.x", "dimension"], ["a.m", "metric"]]);
  });
});

describe("the chart model", () => {
  const fields = [field("c.city", "dimension", { label: "Customer city" }), field("o.revenue", "metric", { label: "Revenue", format: "currency" })];

  it("draws one bar per category, in row order", () => {
    const model = chartModel([["Pune", 6], ["Mumbai", "3"], [null, 1]], fields, spec({ x: "c.city", y: ["o.revenue"] }), F);
    expect(model.labels).toEqual(["Pune", "Mumbai", "(no value)"]);
    expect(model.series).toEqual([{ key: "o.revenue", label: "Revenue", values: [6, 3, 1] }]);
    expect(model.format).toBe("currency");
    expect(model.description).toBe("Bar chart of Revenue by Customer city: 3 points.");
  });

  it("pivots a series dimension, sorted by name so colours stay put, gaps left empty", () => {
    const withSeries = [...fields.slice(0, 1), field("o.status", "dimension", { label: "Order status" }), fields[1] as ResultField];
    const rows = [
      ["Pune", "shipped", 5],
      ["Pune", "cancelled", 1],
      ["Mumbai", "shipped", 3],
    ];
    const model = chartModel(rows, withSeries, spec({ x: "c.city", y: ["o.revenue"], series: "o.status", stacked: true }), F);
    expect(model.labels).toEqual(["Pune", "Mumbai"]);
    expect(model.series.map((s) => [s.key, s.values])).toEqual([
      ["cancelled", [1, null]],
      ["shipped", [5, 3]],
    ]);
    expect(model.stacked).toBe(true);
    expect(model.description).toContain("by Customer city and Order status: 2 points, 2 series");
    expect(model.seriesLabel).toBe("Order status");
  });

  it("runs a time line oldest first with period labels", () => {
    const timeFields = [field("o.date.month", "time", { label: "Order date", granularity: "month" }), field("o.count", "metric")];
    const model = chartModel(
      [["2026-11-01T00:00:00.000", 2], ["2026-08-01T00:00:00.000", 9], ["2026-10-01T00:00:00.000", 4]],
      timeFields,
      spec({ type: "line", x: "o.date.month", y: ["o.count"], horizontal: true }),
      F,
    );
    expect(model.labels).toEqual(["Aug 2026", "Oct 2026", "Nov 2026"]);
    expect(model.series[0]?.values).toEqual([9, 4, 2]);
    expect(model.horizontal).toBe(false); // lines never lie on their side
  });

  it.each([
    ["a column the result lacks", spec({ x: "c.nope", y: ["o.revenue"] })],
    ["no metric", spec({ x: "c.city", y: [] })],
    ["a spec with no plot", spec({ type: "kpi", y: ["o.revenue"] })],
  ])("refuses %s", (_, bad) => {
    expect(() => chartModel([["Pune", 1]], fields, bad, F)).toThrow(ChartModelError);
  });
});

const theme: ChartTheme = {
  series: ["#111111", "#222222", "#333333", "#444444", "#555555", "#666666"],
  grid: "#eeeeee",
  text: "#000000",
  muted: "#777777",
  surface: "#ffffff",
  font: "Inter",
};

describe("the Chart.js config", () => {
  const fields = [field("c.city", "dimension", { label: "Customer city" }), field("o.revenue", "metric", { label: "Revenue", format: "currency" })];
  const bar = chartModel([["Pune", 6], ["Mumbai", 3]], fields, spec({ x: "c.city", y: ["o.revenue"], horizontal: true }), F);

  it("draws bars rounded at the data end, lying down when labels are long, one series without a legend", () => {
    const config = chartJsConfig(bar, theme, F, true);
    const dataset = config.data.datasets[0] as unknown as Record<string, unknown>;
    expect(config.type).toBe("bar");
    expect(config.options?.indexAxis).toBe("y");
    expect(dataset).toMatchObject({ backgroundColor: "#111111", borderRadius: 4, borderSkipped: "start", borderWidth: 0 });
    expect(config.options?.plugins?.legend?.display).toBe(false);
    expect(config.options?.animation).toBe(false); // reduced motion
  });

  it("colours series in fixed slot order, shows a legend and parts stacks with the surface", () => {
    const rows = [["Pune", "a", 1], ["Pune", "b", 2]];
    const sf = [fields[0] as ResultField, field("o.s", "dimension"), fields[1] as ResultField];
    const stacked = chartModel(rows, sf, spec({ x: "c.city", y: ["o.revenue"], series: "o.s", stacked: true }), F);
    const config = chartJsConfig(stacked, theme, F);
    const sets = config.data.datasets as unknown as Record<string, unknown>[];
    expect(sets.map((d) => d.backgroundColor)).toEqual(["#111111", "#222222"]);
    expect(sets[0]).toMatchObject({ borderColor: "#ffffff", borderWidth: 2 });
    expect(config.options?.plugins?.legend?.display).toBe(true);
  });

  it("formats ticks and tooltips in the metric's format", () => {
    const config = chartJsConfig(bar, theme, F);
    const scales = config.options?.scales as Record<string, { ticks: { callback: (v: number) => string } }>;
    expect(scales.x?.ticks.callback(600000)).toBe("₹6L"); // value axis is x when horizontal
    const label = config.options?.plugins?.tooltip?.callbacks?.label as unknown as (item: unknown) => string;
    expect(label({ dataset: { label: "Revenue" }, raw: 600000 })).toBe(" Revenue: ₹6,00,000.00");
  });

  it("draws lines 2px wide with markers only when points are few", () => {
    const timeFields = [field("t.m", "time", { granularity: "month" }), field("o.n", "metric")];
    const line = chartModel([["2026-01-01", 1]], timeFields, spec({ type: "line", x: "t.m", y: ["o.n"] }), F);
    const dataset = chartJsConfig(line, theme, F).data.datasets[0] as unknown as Record<string, unknown>;
    expect(dataset).toMatchObject({ type: "line", borderWidth: 2, pointRadius: 4 });
  });

  it("draws nothing where there is no canvas context", async () => {
    const canvas = document.createElement("canvas");
    await expect(chartJsRenderer.mount(canvas, bar, theme, F)).resolves.toBeNull();
  });
});

describe("chart renderers", () => {
  const renderer = (id: string, kinds: string[]): ChartRenderer => ({
    id,
    supports: (kind) => kinds.includes(kind),
    mount: () => Promise.resolve(null),
  });

  it("are picked by UI_CHART_RENDERER, falling back to one that draws the kind", () => {
    const registry = new ChartRendererRegistry().register(renderer("chartjs", ["bar", "line"])).register(renderer("uplot", ["line"]));
    expect(registry.pick("uplot", "line")?.id).toBe("uplot");
    expect(registry.pick("uplot", "bar")?.id).toBe("chartjs");
    expect(registry.pick("missing", "bar")?.id).toBe("chartjs");
    expect(new ChartRendererRegistry().pick("chartjs", "bar")).toBeNull();
  });
});
