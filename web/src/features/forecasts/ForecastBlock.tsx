/**
 * The forecast answer block (P8.8): under a chat answer about a series over time, that
 * series' published forecast as a fan chart, its range, how it was chosen, and a link to
 * the explorer.
 */
import { TrendingUp } from "lucide-react";
import { useMemo } from "react";
import { Link } from "react-router";

import { useConfig } from "../../config";
import { Badge } from "../../ui";
import { metricText, periodLabel } from "../chat/blocks/format";
import type { BlockProps } from "../chat/blocks/registry";
import { MODEL_LABEL, type ForecastBlockData } from "./api";
import { FanChart } from "./FanChart";

export function ForecastBlock({ data }: BlockProps<ForecastBlockData>) {
  const config = useConfig();
  const formats = useMemo(() => ({ locale: config.ui.defaultLocale, currency: config.ui.currency }), [config.ui.defaultLocale, config.ui.currency]);
  const format = data.format;
  const narrowest = [...data.intervals].sort((a, b) => a.level - b.level)[0];
  const horizon = data.periods.length;
  const explorer = config.ui.features.includes("forecasts") ? config.uiRoutes.forecasts : null;
  return (
    <section aria-label="Forecast" className="space-y-3 rounded-md border border-border p-3">
      <header className="flex flex-wrap items-center gap-2">
        <TrendingUp aria-hidden className="size-4 text-accent" />
        <h3 className="text-sm font-semibold text-fg">
          Forecast: {data.title}, {data.label}
        </h3>
        {data.fallback ? <Badge tone="warning">Baseline, flagged</Badge> : <Badge tone="success">{MODEL_LABEL[data.model] ?? data.model}</Badge>}
      </header>
      <p className="text-sm text-fg">
        Next {data.granularity} ({periodLabel(data.periods[0] ?? null, data.granularity, formats.locale)}):{" "}
        <span className="font-medium tabular-nums">{metricText(data.point[0] ?? null, format, formats)}</span>
        {narrowest && (
          <>
            , {narrowest.level}% likely between {metricText(narrowest.lower[0] ?? null, format, formats)} and{" "}
            {metricText(narrowest.upper[0] ?? null, format, formats)}
          </>
        )}
        .
      </p>
      <FanChart
        label={`${data.title}, ${data.label}`}
        format={format}
        granularity={data.granularity}
        historyPeriods={[]}
        history={[]}
        periods={data.periods}
        point={data.point}
        intervals={data.intervals}
        height={200}
      />
      <p className="text-xs text-muted">
        {data.fallback
          ? `The seasonal baseline is published: ${data.reason || "no model beat it in backtests"}.`
          : data.mase !== null && data.baseline_mase !== null
            ? `${MODEL_LABEL[data.model] ?? data.model} beat the seasonal baseline in ${data.folds} backtests (error ${data.mase.toFixed(2)} against ${data.baseline_mase.toFixed(2)}).`
            : `${MODEL_LABEL[data.model] ?? data.model}.`}{" "}
        {horizon} {data.granularity}s ahead.
        {explorer && (
          <>
            {" "}
            <Link to={explorer} className="font-medium text-accent underline">
              Open in Forecasts
            </Link>
          </>
        )}
      </p>
    </section>
  );
}
