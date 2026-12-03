/**
 * The signed-in user's past conversations (P4.3), newest first, from ROUTE_SESSIONS. Each is
 * a link to the chat page with ``?session=<id>``, so it opens in place, in a new tab, or
 * after a reload, the same way.
 */
import { useQuery } from "@tanstack/react-query";
import { History as HistoryIcon, MessagesSquare } from "lucide-react";
import { Link } from "react-router";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import { cx, errorText } from "../../ui";
import type { ConversationSummary } from "./types";

export const HISTORY_KEY = ["chat", "history"] as const;
export const SESSION_PARAM = "session";

const UNITS: readonly [Intl.RelativeTimeFormatUnit, number][] = [
  ["year", 365 * 24 * 3600],
  ["month", 30 * 24 * 3600],
  ["week", 7 * 24 * 3600],
  ["day", 24 * 3600],
  ["hour", 3600],
  ["minute", 60],
];

/** "3 hours ago", "yesterday", "just now", in the configured locale. */
export function ago(iso: string, locale: string, now: Date = new Date()): string {
  const seconds = (new Date(iso).getTime() - now.getTime()) / 1000;
  const format = new Intl.RelativeTimeFormat(locale, { numeric: "auto" });
  for (const [unit, size] of UNITS) {
    if (Math.abs(seconds) >= size) return format.format(Math.round(seconds / size), unit);
  }
  return format.format(0, "second"); // "now"
}

export function History({ current, path }: { current: string | null; path: string }) {
  const api = useApi();
  const config = useConfig();
  const history = useQuery({
    queryKey: HISTORY_KEY,
    queryFn: () => api.getJson<ConversationSummary[]>("sessions", `?limit=${config.ui.pageSize}`),
  });

  return (
    <nav aria-label="Conversation history" className="flex min-h-0 flex-col gap-2">
      <h2 className="flex items-center gap-1.5 px-1 text-xs font-semibold uppercase tracking-wide text-subtle">
        <HistoryIcon aria-hidden className="size-3.5" /> History
      </h2>
      {history.isPending && <p className="px-1 text-xs text-muted">Loading…</p>}
      {history.isError && (
        <p role="alert" className="px-1 text-xs text-danger">
          {errorText(history.error) ?? "History couldn't be loaded."}
        </p>
      )}
      {history.data?.length === 0 && (
        <p className="flex items-center gap-1.5 px-1 text-xs text-muted">
          <MessagesSquare aria-hidden className="size-3.5" /> Your conversations will appear here.
        </p>
      )}
      {!!history.data?.length && (
        <ul className="space-y-0.5 overflow-y-auto">
          {history.data.map((c) => {
            const active = c.session_id === current;
            return (
              <li key={c.session_id}>
                <Link
                  to={{ pathname: path, search: `?${SESSION_PARAM}=${encodeURIComponent(c.session_id)}` }}
                  aria-current={active ? "page" : undefined}
                  title={c.last_headline || c.last_question}
                  className={cx(
                    "block rounded-md px-2 py-1.5 text-sm hover:bg-surface-muted",
                    active ? "bg-accent-soft text-fg" : "text-muted",
                  )}
                >
                  <span className="block truncate font-medium text-fg">{c.title}</span>
                  <span className="block truncate text-xs text-subtle">
                    {c.turns} {c.turns === 1 ? "question" : "questions"} · {ago(c.last_asked_at, config.ui.defaultLocale)}
                  </span>
                </Link>
              </li>
            );
          })}
        </ul>
      )}
    </nav>
  );
}
