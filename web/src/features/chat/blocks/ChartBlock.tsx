import { BarChart3 } from "lucide-react";
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

import { useConfig } from "../../../config";
import type { ChartSpec, ResultField, Scalar } from "../types";
import { metricShort, metricText, toNumber, type Formats } from "./format";
import { ChartModelError, chartModel, type ChartModel } from "./charts/model";
import { readChartTheme } from "./charts/registry";
import { useBlocks, type BlockProps } from "./registry";

export interface ChartData {
  readonly spec: ChartSpec;
  readonly fields: readonly ResultField[];
  readonly rows: readonly (readonly Scalar[])[];
}

// ------------------------------------------------------------------ theme changes

const DARK = "(prefers-color-scheme: dark)";

function subscribeTheme(onChange: () => void): () => void {
  const observer = new MutationObserver(onChange);
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-mode", "data-theme"] });
  const media = window.matchMedia?.(DARK);
  media?.addEventListener("change", onChange);
  return () => {
    observer.disconnect();
    media?.removeEventListener("change", onChange);
  };
}

function themeSnapshot(): string {
  const root = document.documentElement;
  return `${root.dataset.theme ?? ""}|${root.dataset.mode ?? ""}|${window.matchMedia?.(DARK).matches ? "dark" : "light"}`;
}

/** Changes whenever the colours a chart was drawn with may have changed. */
export const useThemeVersion = () => useSyncExternalStore(subscribeTheme, themeSnapshot);

// ------------------------------------------------------------------ KPI

function KpiFigures({ data, formats }: { data: ChartData; formats: Formats }) {
  const row = data.rows[0] ?? [];
  const metrics = data.spec.y
    .map((name) => ({ field: data.fields.find((f) => f.name === name), index: data.fields.findIndex((f) => f.name === name) }))
    .filter((m): m is { field: ResultField; index: number } => m.field !== undefined);
  return (
    <dl className="flex flex-wrap gap-3" aria-label="Key figures">
      {metrics.map(({ field, index }) => {
        const value = row[index] ?? null;
        const n = toNumber(value);
        return (
          <div key={field.name} className="min-w-40 rounded-md border border-border bg-surface-muted/50 px-4 py-3">
            <dt className="text-xs font-medium text-muted">{field.label}</dt>
            <dd className="mt-1 text-2xl font-semibold tabular-nums text-fg" title={metricText(value, field.format, formats)}>
              {n === null ? metricText(value, field.format, formats) : metricShort(n, field.format, formats)}
            </dd>
          </div>
        );
      })}
    </dl>
  );
}

// ------------------------------------------------------------------ plotted charts

function height(model: ChartModel): number {
  if (!model.horizontal) return 280;
  return Math.min(520, Math.max(200, model.labels.length * 28 + 72));
}

function Plot({ model, formats }: { model: ChartModel; formats: Formats }) {
  const config = useConfig();
  const { charts } = useBlocks();
  const canvas = useRef<HTMLCanvasElement>(null);
  const theme = useThemeVersion();
  const renderer = charts.pick(config.ui.chartRenderer, model.kind);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const element = canvas.current;
    if (!renderer || !element) return;
    let handle: { destroy(): void } | null = null;
    let cancelled = false;
    renderer
      .mount(element, model, readChartTheme(element), formats)
      .then((h) => {
        if (cancelled) h?.destroy();
        else handle = h;
      })
      .catch((error: unknown) => {
        console.error("chart failed to draw", error);
        if (!cancelled) setFailed(true);
      });
    return () => {
      cancelled = true;
      handle?.destroy();
    };
  }, [renderer, model, formats, theme]);

  if (!renderer || failed) {
    return (
      <p className="text-xs text-muted">
        {failed ? "The chart couldn't be drawn" : `No chart renderer draws ${model.kind} charts here`}; the table below has the data.
      </p>
    );
  }
  return (
    <div className="relative w-full" style={{ height: height(model) }}>
      <canvas ref={canvas} role="img" aria-label={model.description} data-renderer={renderer.id}>
        {model.description}
      </canvas>
    </div>
  );
}

/** The chart the backend chose: key figures for single values, else a plotted bar or line. */
export function ChartBlock({ data }: BlockProps<ChartData>) {
  const config = useConfig();
  const locale = config.ui.defaultLocale;
  const currency = config.ui.currency;
  const formats = useMemo(() => ({ locale, currency }), [locale, currency]);
  const plotted = useMemo(() => {
    if (data.spec.type === "kpi" || data.spec.type === "table") return null;
    try {
      return { model: chartModel(data.rows, data.fields, data.spec, formats), error: null };
    } catch (error) {
      if (error instanceof ChartModelError) return { model: null, error: error.message };
      throw error;
    }
  }, [data, formats]);

  if (data.spec.type === "table") return null;
  if (data.spec.type === "kpi") return <KpiFigures data={data} formats={formats} />;
  if (!plotted?.model) {
    return <p className="text-xs text-muted">This result can't be drawn as a chart ({plotted?.error}); the table below has the data.</p>;
  }
  const { model } = plotted;
  return (
    <figure className="space-y-2">
      <figcaption className="flex items-center gap-1.5 text-xs font-medium text-muted">
        <BarChart3 aria-hidden className="size-3.5" />
        {model.yLabel} by {model.xLabel}
        {model.seriesLabel && ` and ${model.seriesLabel}`}
      </figcaption>
      <Plot model={model} formats={formats} />
    </figure>
  );
}
