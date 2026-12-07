import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { MessageSquareText, Play, RotateCcw, TrendingUp } from "lucide-react";
import { useMemo, useState, type FormEvent } from "react";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import {
  Alert,
  Badge,
  Button,
  Card,
  controlClass,
  EmptyState,
  errorText,
  Field,
  formatPercent,
  formatTime,
  Loading,
  PageHeader,
  Select,
  StatTile,
  subPath,
  Toolbar,
} from "../../ui";
import { metricText, periodLabel, type Formats } from "../chat/blocks/format";
import {
  FORECASTS_KEY,
  MODEL_LABEL,
  segmentId,
  STATUS_LABEL,
  type Adjustment,
  type AdjustmentKind,
  type CatalogView,
  type Explanation,
  type ForecastView,
  type ScenarioView,
  type SeriesView,
} from "./api";
import { FanChart } from "./FanChart";

const HISTORY_SHOWN = 26;

// ------------------------------------------------------------------ backtest

function Backtest({ series, levels, formats, format }: { series: SeriesView; levels: number[]; formats: Formats; format: ForecastView["format"] }) {
  const { ui } = useConfig();
  const better = series.mase !== null && series.baseline_mase ? 1 - series.mase / series.baseline_mase : null;
  const items: [string, React.ReactNode][] = [
    ["Model", `${MODEL_LABEL[series.model] ?? series.model}${series.label_model ? ` · ${series.label_model}` : ""}`],
  ];
  if (series.fallback) items.push(["Why the baseline", series.reason || "No model beat it"]);
  if (series.mase !== null) {
    items.push([
      "Backtest error (MASE)",
      series.baseline_mase !== null && !series.fallback
        ? `${series.mase.toFixed(2)} against the baseline's ${series.baseline_mase.toFixed(2)}${better !== null ? ` (${formatPercent(better, ui.defaultLocale)} lower)` : ""}`
        : series.mase.toFixed(2),
    ]);
  }
  if (series.rmse !== null) items.push(["Typical miss per period", metricText(series.rmse, format, formats)]);
  items.push(["Backtest folds", series.folds ? String(series.folds) : "Not backtested"]);
  for (const level of levels) {
    const covered = series.coverage[String(level)];
    if (covered !== undefined) items.push([`${level}% range held`, `${formatPercent(covered, ui.defaultLocale)} of past outcomes`]);
  }
  if (series.widen > 1) items.push(["Ranges widened", `${series.widen.toFixed(2)}× to match backtest error`]);
  if (series.adjustment > 0.001) items.push(["Adjusted to add up", `up to ${formatPercent(series.adjustment, ui.defaultLocale)}`]);
  return (
    <Card
      title="How it was chosen"
      actions={series.fallback ? <Badge tone="warning">Baseline, flagged</Badge> : <Badge tone="success">Beat the baseline</Badge>}
    >
      <dl className="divide-y divide-border text-sm">
        {items.map(([label, value]) => (
          <div key={label} className="grid grid-cols-[minmax(0,11rem)_minmax(0,1fr)] gap-3 py-1.5 first:pt-0 last:pb-0">
            <dt className="text-xs font-medium text-muted">{label}</dt>
            <dd className="text-fg">{value}</dd>
          </div>
        ))}
      </dl>
    </Card>
  );
}

// ------------------------------------------------------------------ explanation

function ExplainCard({ specId, series }: { specId: string; series: SeriesView }) {
  const api = useApi();
  const explain = useMutation({
    mutationFn: () => api.postJson<Explanation>("forecasts", subPath(specId, "explanation"), { segment: series.segment }),
  });
  const result = explain.data;
  return (
    <Card
      title="In plain words"
      actions={
        <Button size="sm" icon={MessageSquareText} onClick={() => explain.mutate()} disabled={explain.isPending}>
          {result ? "Explain again" : "Explain"}
        </Button>
      }
    >
      {explain.isPending && <Loading>Writing the explanation…</Loading>}
      {explain.isError && <Alert>{errorText(explain.error)}</Alert>}
      {result && !explain.isPending ? (
        <div className="space-y-2 text-sm text-fg" aria-label="Explanation">
          <p className="font-medium">{result.headline}</p>
          <p>{result.outlook}</p>
          <p>{result.range}</p>
          <p className="text-muted">{result.basis}</p>
          {result.caveats && <p className="text-muted">{result.caveats}</p>}
          {result.fallback && <p className="text-xs text-subtle">Written from a template: the model's answer didn't pass the checks.</p>}
        </div>
      ) : (
        !explain.isPending && <p className="text-sm text-muted">What to expect, how sure it is and why this model, every number checked against the forecast.</p>
      )}
    </Card>
  );
}

// ------------------------------------------------------------------ scenarios

const KINDS: { value: AdjustmentKind; label: string }[] = [
  { value: "scale", label: "Raise or lower by a percentage" },
  { value: "shift", label: "Add an amount each period" },
  { value: "trend", label: "Grow by a percentage each period" },
  { value: "exclude_history", label: "Leave out part of the history" },
  { value: "model", label: "Use another model" },
];

function ScenarioCard({
  view,
  series,
  onResult,
}: {
  view: ForecastView;
  series: SeriesView;
  onResult: (result: ScenarioView | null) => void;
}) {
  const api = useApi();
  const { ui } = useConfig();
  const [kind, setKind] = useState<AdjustmentKind>("scale");
  const [value, setValue] = useState("10");
  const [model, setModel] = useState("ets");
  const history = kind === "exclude_history";
  const periods = history ? view.history_periods : view.periods;
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const run = useMutation({
    mutationFn: (adjustment: Adjustment) =>
      api.postJson<ScenarioView>("forecasts", subPath(view.spec_id, "scenarios"), { name: `What if: ${series.label}`, adjustments: [adjustment] }),
    onSuccess: onResult,
  });
  const percent = kind === "scale" || kind === "trend";
  const submit = (e: FormEvent) => {
    e.preventDefault();
    const adjustment: Adjustment = { kind, segment: series.segment };
    if (kind === "model") adjustment.model = model;
    else if (!history) adjustment.value = percent ? Number(value) / 100 : Number(value);
    const first = start || (history ? (periods[periods.length - 1] ?? "") : "");
    if (first) adjustment.start = first;
    if (end) adjustment.end = end;
    run.mutate(adjustment);
  };
  const periodOptions = (blank: string) => [
    { value: "", label: blank },
    ...periods.map((p) => ({ value: p, label: periodLabel(p, view.granularity, ui.defaultLocale) })),
  ];
  return (
    <Card title="What if" description={`Change ${series.label} and see what moves. The published forecast stays as it is.`}>
      <form className="space-y-3" onSubmit={submit} aria-label="Scenario">
        <Select label="Change" value={kind} onChange={(v) => { setKind(v as AdjustmentKind); setStart(""); setEnd(""); }} options={KINDS} />
        {kind === "model" ? (
          <Select
            label="Model"
            value={model}
            onChange={setModel}
            options={["seasonal_naive", "ets", "arima", "gbm"].map((m) => ({ value: m, label: MODEL_LABEL[m] ?? m }))}
          />
        ) : (
          !history && (
            <Field label={percent ? "Percent" : "Amount per period"}>
              <input id="scenario-value" type="number" step="any" required className={controlClass} value={value} onChange={(e) => setValue(e.target.value)} />
            </Field>
          )
        )}
        {kind !== "model" && (
          <div className="grid grid-cols-2 gap-3">
            <Select label="From" value={start} onChange={setStart} options={periodOptions(history ? "The latest period" : "The first period")} />
            <Select label="To" value={end} onChange={setEnd} options={periodOptions(history ? "The same period" : "The last period")} />
          </div>
        )}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" variant="primary" icon={Play} disabled={run.isPending}>
            Run scenario
          </Button>
          <Button icon={RotateCcw} onClick={() => { run.reset(); onResult(null); }}>
            Back to published
          </Button>
        </div>
        {run.isError && <Alert>{errorText(run.error)}</Alert>}
      </form>
    </Card>
  );
}

function ScenarioSummary({ result, series, view, formats }: { result: ScenarioView; series: SeriesView; view: ForecastView; formats: Formats }) {
  const { ui } = useConfig();
  const id = segmentId(series.segment, view.hierarchy);
  const mine = result.series.find((s) => segmentId(s.segment, view.hierarchy) === id);
  const moved = result.series.filter((s) => s.total_delta !== 0);
  return (
    <Card title={result.name} label="Scenario result">
      {mine && (
        <p className="text-sm text-fg">
          {series.label}: {mine.total_delta >= 0 ? "+" : ""}
          {metricText(mine.total_delta, view.format, formats)} over the {view.periods.length} periods
          {mine.change !== null && ` (${mine.change >= 0 ? "+" : ""}${formatPercent(mine.change, ui.defaultLocale)})`}.
        </p>
      )}
      <ul className="mt-2 space-y-1 text-xs text-muted" aria-label="Series that moved">
        {moved.map((s) => (
          <li key={segmentId(s.segment, view.hierarchy)}>
            {s.label}: {s.total_delta >= 0 ? "+" : ""}
            {metricText(s.total_delta, view.format, formats)}
          </li>
        ))}
      </ul>
      {result.notes.map((n) => (
        <p key={n} className="mt-2 text-xs text-subtle">
          {n}
        </p>
      ))}
    </Card>
  );
}

// ------------------------------------------------------------------ the explorer

function Explorer({ specId, canScenario }: { specId: string; canScenario: boolean }) {
  const api = useApi();
  const { ui } = useConfig();
  const formats = useMemo(() => ({ locale: ui.defaultLocale, currency: ui.currency }), [ui.defaultLocale, ui.currency]);
  const forecast = useQuery({
    queryKey: [...FORECASTS_KEY, specId],
    queryFn: () => api.getJson<ForecastView>("forecasts", specId),
  });
  const [chosen, setChosen] = useState("[]");
  const [scenario, setScenario] = useState<ScenarioView | null>(null);
  const view = forecast.data;
  if (forecast.isPending) return <Loading>Loading the forecast…</Loading>;
  if (forecast.isError || !view) return <Alert>{errorText(forecast.error)}</Alert>;
  const series = view.series.find((s) => segmentId(s.segment, view.hierarchy) === chosen) ?? view.series[0];
  if (!series) return <Alert>This forecast has no series.</Alert>;
  const id = segmentId(series.segment, view.hierarchy);
  const shownScenario = scenario?.series.find((s) => segmentId(s.segment, view.hierarchy) === id);
  const first = [...series.intervals].sort((a, b) => a.level - b.level)[0];
  const total = series.point.reduce((sum, v) => sum + v, 0);
  return (
    <div className="space-y-4">
      <Toolbar label="Choose a series">
        <Select
          label="Series"
          value={id}
          onChange={(v) => {
            setChosen(v);
            setScenario(null);
          }}
          options={view.series.map((s) => ({
            value: segmentId(s.segment, view.hierarchy),
            label: `${"· ".repeat(s.level)}${s.label}${s.fallback ? " (baseline)" : ""}`,
          }))}
        />
        <p className="self-end pb-2 text-xs text-muted">
          Published {formatTime(view.published_at, ui.defaultLocale)} · {view.version}
        </p>
      </Toolbar>
      <div className="grid gap-3 sm:grid-cols-3">
        <StatTile
          label={`Next ${view.granularity}`}
          value={metricText(series.point[0] ?? null, view.format, formats)}
          hint={periodLabel(view.periods[0] ?? null, view.granularity, ui.defaultLocale)}
        />
        <StatTile
          label={`${first?.level ?? ""}% range, next ${view.granularity}`}
          value={first ? `${metricText(first.lower[0] ?? null, view.format, formats)} – ${metricText(first.upper[0] ?? null, view.format, formats)}` : "—"}
        />
        <StatTile label={`Total over ${view.periods.length} ${view.granularity}s`} value={metricText(total, view.format, formats)} />
      </div>
      <div className="grid gap-4 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <div className="space-y-4">
          <Card title={`${view.title}: ${series.label}`} label="Forecast chart">
            <FanChart
              label={`${view.title}, ${series.label}`}
              format={view.format}
              granularity={view.granularity}
              historyPeriods={view.history_periods}
              history={series.history}
              periods={view.periods}
              point={series.point}
              intervals={series.intervals}
              scenario={shownScenario && scenario ? { name: "Scenario", point: shownScenario.point } : null}
              historyShown={HISTORY_SHOWN}
            />
          </Card>
          {scenario && <ScenarioSummary result={scenario} series={series} view={view} formats={formats} />}
        </div>
        <div className="space-y-4">
          <Backtest series={series} levels={view.levels} formats={formats} format={view.format} />
          <ExplainCard key={`explain-${id}`} specId={view.spec_id} series={series} />
          {canScenario && view.can_scenario && <ScenarioCard key={`scenario-${id}`} view={view} series={series} onResult={setScenario} />}
        </div>
      </div>
      {view.notes.length > 0 && (
        <Card title="Notes from the run">
          <ul className="list-disc space-y-1 pl-5 text-xs text-muted">
            {view.notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        </Card>
      )}
    </div>
  );
}

/** Forecasts (P8.8): pick a published forecast and a series; see its fan chart, how it was
 * chosen, an explanation, and what-if scenarios. */
export function ForecastsPage() {
  const api = useApi();
  const client = useQueryClient();
  const catalog = useQuery({
    queryKey: [...FORECASTS_KEY, "catalog"],
    queryFn: () => api.getJson<CatalogView>("forecasts"),
  });
  const [picked, setPicked] = useState("");
  const runNow = useMutation({
    mutationFn: () => api.postJson<CatalogView>("forecasts", "run"),
    onSuccess: (view) => {
      client.setQueryData([...FORECASTS_KEY, "catalog"], view);
      void client.invalidateQueries({ queryKey: FORECASTS_KEY });
    },
  });
  const items = catalog.data?.items ?? [];
  const published = items.filter((i) => i.published);
  const specId = picked || published[0]?.spec_id || "";
  return (
    <section className="space-y-6">
      <PageHeader
        title="Forecasts"
        description="Certified metrics forecast ahead, for the whole business and every state and city. A model is published only when it beats the seasonal baseline in backtests; otherwise the baseline is, flagged."
        actions={
          catalog.data?.can_run && (
            <Button icon={Play} onClick={() => runNow.mutate()} disabled={runNow.isPending}>
              {runNow.isPending ? "Running…" : "Run forecasts now"}
            </Button>
          )
        }
      >
        {published.length > 0 && (
          <Toolbar label="Forecast">
            <Select
              label="Forecast"
              value={specId}
              onChange={setPicked}
              options={published.map((i) => ({ value: i.spec_id, label: `${i.title} (${i.series} series, ${i.flagged} on the baseline)` }))}
            />
          </Toolbar>
        )}
      </PageHeader>
      {catalog.isError && <Alert>{errorText(catalog.error)}</Alert>}
      {runNow.isError && <Alert>{errorText(runNow.error)}</Alert>}
      {catalog.isPending && <Loading>Loading forecasts…</Loading>}
      {!catalog.isPending && published.length === 0 && (
        <Card>
          <EmptyState icon={TrendingUp} title="No forecasts published yet">
            <p>Forecasts run on their schedule; only certified metrics are forecast.</p>
            <ul className="mt-3 space-y-1 text-left text-xs">
              {items.map((i) => (
                <li key={i.spec_id}>
                  <span className="font-medium text-fg">{i.title}</span>: {STATUS_LABEL[i.status] ?? i.status}
                  {i.notes[0] ? `. ${i.notes[0]}` : ""}
                </li>
              ))}
            </ul>
          </EmptyState>
        </Card>
      )}
      {specId && <Explorer key={specId} specId={specId} canScenario={catalog.data?.can_scenario ?? false} />}
      {published.length > 0 && items.some((i) => !i.published || i.status !== "ok") && (
        <Card title="Not published" label="Not published">
          <ul className="space-y-1 text-xs text-muted">
            {items
              .filter((i) => !i.published || i.status !== "ok")
              .map((i) => (
                <li key={i.spec_id}>
                  <span className="font-medium text-fg">{i.title}</span>: {STATUS_LABEL[i.status] ?? i.status}
                  {i.notes[0] ? `. ${i.notes[0]}` : ""}
                </li>
              ))}
          </ul>
        </Card>
      )}
    </section>
  );
}
