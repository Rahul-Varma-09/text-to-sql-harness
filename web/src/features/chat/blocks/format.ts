/**
 * How result values read in blocks, matching the answer text (harness/query/numbers.py and
 * compose.py): currency in UI_CURRENCY, percent metrics already in percent (12.5 → 12.5%),
 * time buckets by their granularity, and a missing value shown as "(no value)".
 */
import type { Granularity, ResultField, Scalar } from "../types";

export const NO_VALUE = "(no value)";

export interface Formats {
  readonly locale: string;
  readonly currency: string;
}

/** A metric value as a number: databases often send decimals as text ("1234.50"). */
export function toNumber(value: Scalar): number | null {
  if (typeof value === "number") return Number.isFinite(value) ? value : null;
  if (typeof value === "string" && value.trim() !== "") {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

/** The calendar day a time bucket starts on, from "2026-11-01" or "2026-11-01T00:00:00.000". */
export function toDay(value: Scalar): Date | null {
  if (typeof value !== "string") return null;
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value);
  if (!match) return null;
  const [, y, m, d] = match;
  const day = new Date(Date.UTC(Number(y), Number(m) - 1, Number(d)));
  return Number.isNaN(day.getTime()) ? null : day;
}

function dayText(day: Date, locale: string): string {
  return new Intl.DateTimeFormat(locale, { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" }).format(day);
}

export function periodLabel(value: Scalar, granularity: Granularity | null, locale: string): string {
  if (value === null) return NO_VALUE;
  const day = toDay(value);
  if (!day) return String(value);
  switch (granularity) {
    case "year":
      return String(day.getUTCFullYear());
    case "quarter":
      return `Q${Math.floor(day.getUTCMonth() / 3) + 1} ${day.getUTCFullYear()}`;
    case "month":
      return new Intl.DateTimeFormat(locale, { month: "short", year: "numeric", timeZone: "UTC" }).format(day);
    case "week":
      return `week of ${dayText(day, locale)}`;
    default:
      return dayText(day, locale);
  }
}

/** A metric value in full, as the table shows it. */
export function metricText(value: Scalar, format: ResultField["format"], f: Formats): string {
  const n = toNumber(value);
  if (n === null) return value === null ? NO_VALUE : String(value);
  switch (format) {
    case "currency":
      return new Intl.NumberFormat(f.locale, { style: "currency", currency: f.currency, maximumFractionDigits: 2 }).format(n);
    case "percent":
      return `${new Intl.NumberFormat(f.locale, { maximumFractionDigits: 1 }).format(n)}%`;
    default:
      return new Intl.NumberFormat(f.locale, { maximumFractionDigits: 2 }).format(n);
  }
}

/** A metric value in short form, for axis ticks and the KPI figure (₹6.2L, 12K). */
export function metricShort(value: number, format: ResultField["format"], f: Formats): string {
  switch (format) {
    case "currency":
      return new Intl.NumberFormat(f.locale, {
        style: "currency",
        currency: f.currency,
        notation: "compact",
        minimumFractionDigits: 0,
        maximumFractionDigits: 1,
      }).format(value);
    case "percent":
      return `${new Intl.NumberFormat(f.locale, { maximumFractionDigits: 1 }).format(value)}%`;
    default:
      return new Intl.NumberFormat(f.locale, { notation: "compact", maximumFractionDigits: 1 }).format(value);
  }
}

/** Any cell as text: metrics formatted, time buckets labelled, everything else as is. */
export function cellText(value: Scalar, field: ResultField, f: Formats): string {
  if (field.role === "metric") return metricText(value, field.format, f);
  if (field.role === "time") return periodLabel(value, field.granularity, f.locale);
  if (value === null || value === "") return NO_VALUE;
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return String(value);
}

/** Fields for a result's columns: the API's when it sent them, else read from the names. */
export function fieldsFor(
  columns: readonly { name: string; native_type: string }[],
  fields: readonly ResultField[],
  metrics: readonly string[],
): ResultField[] {
  const known = new Map(fields.map((field) => [field.name, field]));
  return columns.map(
    (column) =>
      known.get(column.name) ?? {
        name: column.name,
        label: column.name,
        role: metrics.includes(column.name) ? "metric" : "dimension",
        format: "number",
        granularity: null,
      },
  );
}
