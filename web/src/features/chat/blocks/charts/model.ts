/**
 * A chart spec plus the rows, turned into what any chart library draws: category labels and
 * one series per line or bar group. The backend picks the form (harness/query/chart.py);
 * this only reshapes, so every renderer draws the same chart.
 */
import type { ChartSpec, ResultField, Scalar } from "../../types";
import { NO_VALUE, cellText, toNumber, type Formats } from "../format";

export interface ChartSeries {
  /** Stable identity: the metric, or the series dimension's value. Colour follows it. */
  readonly key: string;
  readonly label: string;
  readonly values: readonly (number | null)[];
}

export interface ChartModel {
  readonly kind: "bar" | "line";
  readonly labels: readonly string[];
  readonly series: readonly ChartSeries[];
  readonly horizontal: boolean;
  readonly stacked: boolean;
  readonly format: ResultField["format"];
  readonly xLabel: string;
  readonly yLabel: string;
  /** The dimension whose values are the series, if any. */
  readonly seriesLabel: string | null;
  /** One sentence for screen readers: what is drawn, over what. */
  readonly description: string;
}

export class ChartModelError extends Error {}

type Row = readonly Scalar[];

function column(fields: readonly ResultField[], name: string | null): number {
  const index = name === null ? -1 : fields.findIndex((f) => f.name === name);
  if (index < 0) throw new ChartModelError(`the chart names a column the result lacks: ${name ?? "(none)"}`);
  return index;
}

const sortKey = (value: Scalar) => (value === null ? "" : String(value));

export function chartModel(rows: readonly Row[], fields: readonly ResultField[], spec: ChartSpec, f: Formats): ChartModel {
  if (spec.type !== "bar" && spec.type !== "line") throw new ChartModelError(`a ${spec.type} spec has no plot`);
  if (!spec.y.length) throw new ChartModelError("the chart has no metric");
  const x = column(fields, spec.x);
  const xField = fields[x] as ResultField;
  const ys = spec.y.map((name) => column(fields, name));
  const yFields = ys.map((i) => fields[i] as ResultField);

  // Categories in row order (the query's order); time runs oldest first.
  const order: Scalar[] = [];
  const seen = new Set<string>();
  for (const row of rows) {
    const key = sortKey(row[x] ?? null);
    if (!seen.has(key)) {
      seen.add(key);
      order.push(row[x] ?? null);
    }
  }
  if (xField.role === "time") order.sort((a, b) => sortKey(a).localeCompare(sortKey(b)));
  const position = new Map(order.map((value, i) => [sortKey(value), i]));
  const labels = order.map((value) => cellText(value, xField, f));

  let series: ChartSeries[];
  if (spec.series !== null) {
    const s = column(fields, spec.series);
    const sField = fields[s] as ResultField;
    const y = ys[0] as number;
    const groups = new Map<string, (number | null)[]>();
    for (const row of rows) {
      const name = sortKey(row[s] ?? null);
      if (!groups.has(name)) groups.set(name, labels.map(() => null));
      (groups.get(name) as (number | null)[])[position.get(sortKey(row[x] ?? null)) as number] = toNumber(row[y] ?? null);
    }
    // Sorted by name, so a series keeps its colour whatever order the rows came in.
    series = [...groups.entries()]
      .sort(([a], [b]) => a.localeCompare(b, f.locale, { numeric: true }))
      .map(([name, values]) => ({ key: name, label: name === "" ? NO_VALUE : cellText(name, sField, f), values }));
  } else {
    series = ys.map((y, i) => {
      const values: (number | null)[] = labels.map(() => null);
      for (const row of rows) values[position.get(sortKey(row[x] ?? null)) as number] = toNumber(row[y] ?? null);
      const field = yFields[i] as ResultField;
      return { key: field.name, label: field.label, values };
    });
  }

  const yLabel = yFields.map((field) => field.label).join(", ");
  const seriesLabel = spec.series !== null ? (fields[column(fields, spec.series)] as ResultField).label : null;
  const by = seriesLabel ? ` and ${seriesLabel}` : "";
  const kind = spec.type;
  return {
    kind,
    labels,
    series,
    horizontal: kind === "bar" && spec.horizontal,
    stacked: kind === "bar" && spec.stacked,
    format: (yFields[0] as ResultField).format,
    xLabel: xField.label,
    yLabel,
    seriesLabel,
    description: `${kind === "bar" ? "Bar" : "Line"} chart of ${yLabel} by ${xField.label}${by}: ${labels.length} ${
      labels.length === 1 ? "point" : "points"
    }${series.length > 1 ? `, ${series.length} series` : ""}.`,
  };
}
