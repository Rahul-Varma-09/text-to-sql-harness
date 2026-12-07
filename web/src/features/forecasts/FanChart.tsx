/**
 * The fan chart (P8.8): the series' recent history as a solid line, the forecast as a dashed
 * line continuing it, its prediction intervals as nested bands (the widest palest), and a
 * scenario as a second line when there is one. Chart.js draws it, loaded on first use like the
 * chat charts; the table under it holds every forecast number, for screen readers and for a
 * canvas that can't be drawn.
 */
import type { ChartConfiguration, ChartDataset } from "chart.js";
import { useEffect, useMemo, useRef, useState } from "react";

import { useConfig } from "../../config";
import { table } from "../../ui";
import { useThemeVersion } from "../chat/blocks/ChartBlock";
import { readChartTheme, type ChartTheme } from "../chat/blocks/charts/registry";
import { metricShort, metricText, periodLabel, type Formats } from "../chat/blocks/format";
import type { Granularity, Interval, MetricFormat } from "./api";

export interface FanChartProps {
  readonly label: string;
  readonly format: MetricFormat;
  readonly granularity: Granularity;
  readonly historyPeriods: readonly string[];
  readonly history: readonly (number | null)[];
  readonly periods: readonly string[];
  readonly point: readonly number[];
  readonly intervals: readonly Interval[];
  readonly scenario?: { readonly name: string; readonly point: readonly number[] } | null;
  /** History periods shown before the forecast (the rest stay in the data). */
  readonly historyShown?: number;
  readonly height?: number;
}

/** ``colour`` at ``alpha``, for hex colours (the chart tokens); others pass through mixed. */
function withAlpha(colour: string, alpha: number): string {
  const hex = /^#([0-9a-f]{6})$/i.exec(colour.trim());
  if (!hex) return `color-mix(in srgb, ${colour} ${Math.round(alpha * 100)}%, transparent)`;
  const n = Number.parseInt(hex[1] as string, 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

interface Drawn {
  readonly labels: string[];
  readonly history: (number | null)[];
  readonly forecast: (number | null)[];
  readonly bands: { level: number; lower: (number | null)[]; upper: (number | null)[] }[];
  readonly scenario: (number | null)[] | null;
}

function drawn(p: FanChartProps, locale: string): Drawn {
  const shown = Math.min(p.historyShown ?? p.history.length, p.history.length);
  const past = p.history.slice(p.history.length - shown);
  const pastPeriods = p.historyPeriods.slice(p.historyPeriods.length - shown);
  const gap = (n: number) => Array<number | null>(n).fill(null);
  const lastActual = past.length ? (past[past.length - 1] ?? null) : null;
  // the forecast and the scenario start from the last actual, so the lines join
  const joined = (values: readonly number[]) => [...gap(Math.max(0, past.length - 1)), ...(past.length ? [lastActual] : []), ...values];
  const widestFirst = [...p.intervals].sort((a, b) => b.level - a.level);
  return {
    labels: [...pastPeriods, ...p.periods].map((d) => periodLabel(d, p.granularity, locale)),
    history: [...past, ...gap(p.periods.length)],
    forecast: joined(p.point),
    bands: widestFirst.map((i) => ({
      level: i.level,
      lower: [...gap(past.length), ...i.lower],
      upper: [...gap(past.length), ...i.upper],
    })),
    scenario: p.scenario ? joined(p.scenario.point) : null,
  };
}

export function fanChartConfig(
  p: FanChartProps,
  theme: ChartTheme,
  formats: Formats,
  reducedMotion = false,
): ChartConfiguration<"line", (number | null)[], string> {
  const d = drawn(p, formats.locale);
  const main = theme.series[0] ?? theme.text;
  const other = theme.series[1] ?? theme.muted;
  const font = { family: theme.font || undefined, size: 11 };
  const line = (label: string, data: (number | null)[], colour: string, dashed: boolean): ChartDataset<"line", (number | null)[]> => ({
    type: "line",
    label,
    data,
    borderColor: colour,
    backgroundColor: colour,
    borderWidth: 2,
    borderDash: dashed ? [6, 4] : [],
    pointRadius: 0,
    pointHoverRadius: 4,
    spanGaps: false,
    tension: 0,
    fill: false,
  });
  const alphas = [0.14, 0.26, 0.38];
  const bands = d.bands.flatMap((b, i): ChartDataset<"line", (number | null)[]>[] => [
    { type: "line", label: `${b.level}% low`, data: b.lower, borderWidth: 0, pointRadius: 0, fill: false, borderColor: "transparent" },
    {
      type: "line",
      label: `${b.level}% range`,
      data: b.upper,
      borderWidth: 0,
      pointRadius: 0,
      borderColor: "transparent",
      backgroundColor: withAlpha(main, alphas[i] ?? 0.3),
      fill: "-1",
    },
  ]);
  const datasets = [
    ...bands,
    line("Actual", d.history, theme.text, false),
    line("Forecast", d.forecast, main, true),
    ...(d.scenario && p.scenario ? [line(p.scenario.name, d.scenario, other, true)] : []),
  ];
  return {
    type: "line",
    data: { labels: d.labels, datasets },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      animation: reducedMotion ? false : { duration: 250 },
      interaction: { mode: "index", intersect: false },
      scales: {
        x: {
          grid: { display: false },
          border: { color: theme.grid },
          ticks: { color: theme.muted, font, autoSkip: true, maxRotation: 0, maxTicksLimit: 8 },
        },
        y: {
          border: { display: false },
          grid: { color: theme.grid, drawTicks: false },
          ticks: { color: theme.muted, font, padding: 6, maxTicksLimit: 6, callback: (v: number | string) => metricShort(Number(v), p.format, formats) },
        },
      },
      plugins: {
        legend: {
          display: true,
          position: "top",
          align: "start",
          labels: {
            color: theme.text,
            font,
            boxWidth: 12,
            boxHeight: 8,
            filter: (item) => !String(item.text).endsWith(" low"),
          },
        },
        tooltip: {
          backgroundColor: theme.surface,
          titleColor: theme.text,
          bodyColor: theme.text,
          borderColor: theme.grid,
          borderWidth: 1,
          titleFont: { ...font, weight: "bold" },
          bodyFont: font,
          padding: 8,
          filter: (item) => item.raw !== null && !String(item.dataset.label).endsWith(" low"),
          callbacks: {
            label: (item) => ` ${item.dataset.label ?? ""}: ${metricText(item.raw as number | null, p.format, formats)}`,
          },
        },
      },
    },
  };
}

function describe(p: FanChartProps, formats: Formats): string {
  const first = p.periods[0];
  const last = p.periods[p.periods.length - 1];
  const widest = [...p.intervals].sort((a, b) => a.level - b.level)[0];
  const range = widest
    ? `, ${widest.level}% likely between ${metricText(widest.lower[0] ?? null, p.format, formats)} and ${metricText(widest.upper[0] ?? null, p.format, formats)}`
    : "";
  return (
    `${p.label}: forecast ${p.periods.length} periods from ${periodLabel(first ?? null, p.granularity, formats.locale)} to ` +
    `${periodLabel(last ?? null, p.granularity, formats.locale)}, starting at ${metricText(p.point[0] ?? null, p.format, formats)}${range}.`
  );
}

export function FanChart(props: FanChartProps) {
  const config = useConfig();
  const formats = useMemo(() => ({ locale: config.ui.defaultLocale, currency: config.ui.currency }), [config.ui.defaultLocale, config.ui.currency]);
  const canvas = useRef<HTMLCanvasElement>(null);
  const theme = useThemeVersion();
  const [drawnOk, setDrawnOk] = useState<boolean | null>(null);
  const description = describe(props, formats);
  const levels = [...props.intervals].sort((a, b) => a.level - b.level);
  // redraw when what is drawn changes, not on every render of the page around it
  const signature = JSON.stringify(props);
  const shown = useMemo(() => JSON.parse(signature) as FanChartProps, [signature]);

  useEffect(() => {
    const element = canvas.current;
    if (!element || !element.getContext("2d")) {
      setDrawnOk(false);
      return;
    }
    let chart: { destroy(): void } | null = null;
    let cancelled = false;
    void import("chart.js")
      .then(({ CategoryScale, Chart, Filler, Legend, LineController, LineElement, LinearScale, PointElement, Tooltip }) => {
        if (cancelled) return;
        Chart.register(CategoryScale, Filler, Legend, LineController, LineElement, LinearScale, PointElement, Tooltip);
        const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
        chart = new Chart(element, fanChartConfig(shown, readChartTheme(element), formats, reduced));
        setDrawnOk(true);
      })
      .catch((error: unknown) => {
        console.error("forecast chart failed to draw", error);
        if (!cancelled) setDrawnOk(false);
      });
    return () => {
      cancelled = true;
      chart?.destroy();
    };
  }, [shown, formats, theme]);

  return (
    <figure className="space-y-2">
      <div className="relative w-full" style={{ height: props.height ?? 300 }}>
        <canvas ref={canvas} role="img" aria-label={description}>
          {description}
        </canvas>
      </div>
      {drawnOk === false && <p className="text-xs text-muted">The chart couldn't be drawn here; the table below has every forecast number.</p>}
      <figcaption className="text-xs text-muted">{description}</figcaption>
      <details className="text-sm" open={drawnOk === false}>
        <summary className="cursor-pointer text-xs text-subtle hover:text-muted">Forecast table</summary>
        <div className="mt-2 overflow-x-auto">
          <table aria-label={`${props.label} forecast`} className={table.table}>
            <thead className={table.head}>
              <tr>
                <th className={table.th}>Period</th>
                <th className={table.th}>Forecast</th>
                {levels.map((i) => (
                  <th key={i.level} className={table.th}>
                    {i.level}% range
                  </th>
                ))}
                {props.scenario && <th className={table.th}>{props.scenario.name}</th>}
              </tr>
            </thead>
            <tbody>
              {props.periods.map((period, h) => (
                <tr key={period} className={table.row}>
                  <th scope="row" className={`${table.td} text-left font-normal`}>
                    {periodLabel(period, props.granularity, formats.locale)}
                  </th>
                  <td className={`${table.td} tabular-nums`}>{metricText(props.point[h] ?? null, props.format, formats)}</td>
                  {levels.map((i) => (
                    <td key={i.level} className={`${table.td} tabular-nums`}>
                      {metricText(i.lower[h] ?? null, props.format, formats)} – {metricText(i.upper[h] ?? null, props.format, formats)}
                    </td>
                  ))}
                  {props.scenario && (
                    <td className={`${table.td} tabular-nums`}>{metricText(props.scenario.point[h] ?? null, props.format, formats)}</td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}
