import { ApiError } from "../api";

import { buttonClass, controlClass } from "./components";

export * from "./components";
export * from "./media";

/** Shared control styles (design tokens only); new code uses the components above. */
export const input = controlClass;
export const button = buttonClass("secondary");
export const primary = buttonClass("primary");

const BADGE = "inline-flex items-center rounded-full px-2 py-px text-xs font-medium ring-1 ring-inset";
export const badge = {
  neutral: `${BADGE} bg-surface-muted text-muted ring-border`,
  accent: `${BADGE} bg-accent-soft text-accent ring-accent/25`,
  danger: `${BADGE} bg-danger-soft text-danger ring-danger/25`,
} as const;

/** A readable message for a failed request: the server's reason when it gave one. */
export function errorText(error: unknown): string | null {
  if (!error) return null;
  if (error instanceof ApiError) return error.detail ?? `Request failed (HTTP ${error.status}).`;
  return "Request failed.";
}

/** API sub-paths from segments, each encoded, so no path literal appears in components. */
export const subPath = (...segments: string[]) => segments.map(encodeURIComponent).join("/");

export function formatTime(iso: string | null | undefined, locale: string): string {
  if (!iso) return "—";
  return new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeStyle: "short" }).format(
    new Date(iso),
  );
}

export function formatPercent(value: number | null | undefined, locale: string): string {
  if (value === null || value === undefined) return "—";
  return new Intl.NumberFormat(locale, { style: "percent", maximumFractionDigits: 0 }).format(value);
}

export function formatCount(value: number | null | undefined, locale: string): string {
  if (value === null || value === undefined) return "—";
  return new Intl.NumberFormat(locale).format(value);
}
