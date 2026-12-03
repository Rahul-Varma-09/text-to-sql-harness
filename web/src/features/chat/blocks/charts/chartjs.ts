/**
 * The Chart.js renderer (UI_CHART_RENDERER=chartjs): bar and line. Chart.js is loaded on the
 * first chart, so the chat page doesn't carry it until an answer has a chart. Marks follow
 * the chart conventions: thin 2px lines, bars rounded at the data end only, a surface gap
 * between stacked segments, a recessive grid, a legend only when there are two or more series.
 */
import type { ChartConfiguration, ChartDataset, TooltipItem } from "chart.js";

import { metricShort, metricText, type Formats } from "../format";
import type { ChartModel } from "./model";
import type { ChartHandle, ChartRenderer, ChartTheme } from "./registry";

/** Most series a chart shows (QUERY_CHART_MAX_SERIES caps it upstream); colours never cycle. */
const fallbackColour = (theme: ChartTheme, index: number) => theme.series[index] ?? theme.muted;

export function chartJsConfig(
  model: ChartModel,
  theme: ChartTheme,
  formats: Formats,
  reducedMotion = false,
): ChartConfiguration<"bar" | "line", (number | null)[], string> {
  const several = model.series.length > 1;
  const font = { family: theme.font || undefined, size: 11 };
  const value = (v: number) => metricShort(v, model.format, formats);
  const datasets = model.series.map((series, i): ChartDataset<"bar" | "line", (number | null)[]> => {
    const colour = fallbackColour(theme, i);
    if (model.kind === "line") {
      return {
        type: "line",
        label: series.label,
        data: [...series.values],
        borderColor: colour,
        backgroundColor: colour,
        borderWidth: 2,
        pointRadius: model.labels.length <= 12 ? 4 : 0,
        pointHoverRadius: 5,
        pointBorderColor: theme.surface,
        pointBorderWidth: 2,
        spanGaps: false,
        tension: 0,
      };
    }
    return {
      type: "bar",
      label: series.label,
      data: [...series.values],
      backgroundColor: colour,
      hoverBackgroundColor: colour,
      borderColor: theme.surface,
      borderWidth: model.stacked ? 2 : 0,
      borderSkipped: "start",
      borderRadius: model.stacked ? 0 : 4,
      maxBarThickness: 36,
      categoryPercentage: 0.8,
      barPercentage: several && !model.stacked ? 0.9 : 0.8,
    };
  });
  const valueAxis = {
    stacked: model.stacked,
    beginAtZero: model.kind === "bar",
    border: { display: false },
    grid: { color: theme.grid, drawTicks: false },
    ticks: { color: theme.muted, font, padding: 6, maxTicksLimit: 6, callback: (v: number | string) => value(Number(v)) },
    title: { display: !several, text: model.yLabel, color: theme.muted, font },
  };
  const categoryAxis = {
    stacked: model.stacked,
    border: { color: theme.grid },
    grid: { display: false },
    ticks: { color: theme.muted, font, autoSkip: true, maxRotation: 0 },
    title: { display: true, text: model.xLabel, color: theme.muted, font },
  };
  return {
    type: model.kind,
    data: { labels: [...model.labels], datasets },
    options: {
      indexAxis: model.horizontal ? "y" : "x",
      responsive: true,
      maintainAspectRatio: false,
      animation: reducedMotion ? false : { duration: 250 },
      interaction: { mode: "index", intersect: false, axis: model.horizontal ? "y" : "x" },
      scales: model.horizontal ? { x: valueAxis, y: categoryAxis } : { x: categoryAxis, y: valueAxis },
      plugins: {
        legend: {
          display: several,
          position: "top",
          align: "start",
          labels: { color: theme.text, font, usePointStyle: true, pointStyle: "rectRounded", boxWidth: 8, boxHeight: 8 },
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
          boxPadding: 4,
          usePointStyle: true,
          callbacks: {
            label: (item: TooltipItem<"bar" | "line">) =>
              ` ${item.dataset.label ?? ""}: ${metricText(item.raw as number | null, model.format, formats)}`,
          },
        },
      },
    },
  };
}

export const chartJsRenderer: ChartRenderer = {
  id: "chartjs",
  supports: (kind) => kind === "bar" || kind === "line",
  async mount(canvas, model, theme, formats): Promise<ChartHandle | null> {
    if (!canvas.getContext("2d")) return null;
    const { BarController, BarElement, CategoryScale, Chart, Legend, LineController, LineElement, LinearScale, PointElement, Tooltip } =
      await import("chart.js");
    Chart.register(BarController, BarElement, CategoryScale, LineController, LineElement, LinearScale, PointElement, Tooltip, Legend);
    const reduced = window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
    const chart = new Chart(canvas, chartJsConfig(model, theme, formats, reduced));
    return { destroy: () => chart.destroy() };
  },
};
