/**
 * The Agents page's data: the roster (GET admin/agents, app/agents.py) and the timeline's
 * layout — each agent's tasks placed on a time axis, overlapping ones stacked in rows.
 */
import type { BoardTask, TaskStatus } from "../admin/api";

export interface AgentBudget {
  max_steps: number;
  max_input_tokens: number;
  max_output_tokens: number;
  tool_units: number;
  deadline_s: number;
}

export interface AgentCard {
  kind: string;
  name: string;
  description: string;
  skill: string;
  tier: string;
  tools: string[];
  delegates: string[];
  budget: AgentBudget;
}

export interface AgentRoster {
  agents: AgentCard[];
  max_concurrent: number;
  interactive: string;
  background: string;
  board_size: number;
}

export const ROSTER_KEY = ["admin", "agents"] as const;

export const WINDOWS = [
  { value: "1h", label: "1 hour", ms: 3_600_000 },
  { value: "6h", label: "6 hours", ms: 6 * 3_600_000 },
  { value: "24h", label: "24 hours", ms: 24 * 3_600_000 },
  { value: "7d", label: "7 days", ms: 7 * 24 * 3_600_000 },
] as const;
export type WindowKey = (typeof WINDOWS)[number]["value"];

export const windowOf = (key: WindowKey) => WINDOWS.find((w) => w.value === key) ?? WINDOWS[1];

/** A task as the timeline draws it: when it was queued, ran and ended (or now). */
export interface Bar {
  task: BoardTask;
  queuedAt: number;
  startedAt: number | null;
  endAt: number;
  /** Still queued or running: its end is "now" and moves. */
  open: boolean;
}

export interface Lane {
  kind: string;
  name: string;
  /** Rows of bars that don't overlap, top to bottom. */
  rows: Bar[][];
}

const ms = (iso: string | null) => (iso ? Date.parse(iso) : null);

export function toBar(task: BoardTask, now: number): Bar {
  const queuedAt = ms(task.submitted_at) ?? now;
  const startedAt = ms(task.started_at);
  const finished = ms(task.finished_at);
  return {
    task,
    queuedAt,
    startedAt,
    endAt: finished ?? now,
    open: finished === null,
  };
}

/** Bars in the window [from, to], in one lane per agent (roster order, then any other kind),
 * each lane's bars packed into the fewest rows where none overlap. */
export function lanes(
  tasks: readonly BoardTask[],
  agents: readonly Pick<AgentCard, "kind" | "name">[],
  from: number,
  to: number,
): Lane[] {
  const byKind = new Map<string, Bar[]>();
  for (const task of tasks) {
    const bar = toBar(task, to);
    if (bar.endAt < from || bar.queuedAt > to) continue;
    byKind.set(task.kind, [...(byKind.get(task.kind) ?? []), bar]);
  }
  const named = agents.map((a) => ({ kind: a.kind, name: a.name }));
  const others = [...byKind.keys()]
    .filter((k) => !named.some((a) => a.kind === k))
    .sort();
  return [
    ...named,
    ...others.map((kind) => ({ kind, name: kindName(kind) })),
  ].map(({ kind, name }) => ({
    kind,
    name,
    rows: pack(byKind.get(kind) ?? []),
  }));
}

function pack(bars: Bar[]): Bar[][] {
  const rows: Bar[][] = [];
  for (const bar of [...bars].sort((a, b) => a.queuedAt - b.queuedAt)) {
    const row = rows.find((r) => (r.at(-1)?.endAt ?? -Infinity) < bar.queuedAt);
    if (row) row.push(bar);
    else rows.push([bar]);
  }
  return rows;
}

/** ``agent.metadata_steward`` -> ``Metadata steward``. */
export function kindName(kind: string): string {
  const text = kind.replace(/^agent\./, "").replaceAll("_", " ");
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** About ``count`` evenly spaced round times across [from, to]. */
export function ticks(from: number, to: number, count = 6): number[] {
  const steps = [
    60_000,
    5 * 60_000,
    15 * 60_000,
    30 * 60_000,
    3_600_000,
    3 * 3_600_000,
    6 * 3_600_000,
    12 * 3_600_000,
    86_400_000,
  ];
  const step =
    steps.find((s) => (to - from) / s <= count) ?? steps.at(-1) ?? 86_400_000;
  const out: number[] = [];
  for (let t = Math.ceil(from / step) * step; t <= to; t += step) out.push(t);
  return out;
}

export interface AgentStats {
  running: number;
  queued: number;
  finished: number;
  succeeded: number;
  failed: number;
  /** Median run time of tasks that finished in the window, in ms. */
  medianMs: number | null;
  lastAt: number | null;
}

export function stats(tasks: readonly BoardTask[], from: number): AgentStats {
  const running = tasks.filter((t) => t.status === "running").length;
  const queued = tasks.filter((t) => t.status === "queued").length;
  const done = tasks.filter(
    (t) => t.finished_at && Date.parse(t.finished_at) >= from,
  );
  const durations = done
    .map(
      (t) =>
        Date.parse(t.finished_at ?? t.submitted_at) - Date.parse(t.started_at ?? t.submitted_at),
    )
    .sort((a, b) => a - b);
  const last = tasks
    .map((t) => Date.parse(t.started_at ?? t.submitted_at))
    .sort((a, b) => b - a)[0];
  return {
    running,
    queued,
    finished: done.length,
    succeeded: done.filter((t) => t.status === "succeeded").length,
    failed: done.filter((t) => t.status === "failed").length,
    medianMs: durations[Math.floor((durations.length - 1) / 2)] ?? null,
    lastAt: last ?? null,
  };
}

export function duration(msValue: number): string {
  const s = Math.max(0, Math.round(msValue / 1000));
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  const h = Math.floor(m / 60);
  return `${h}h ${m % 60}m`;
}

export const STATUS_BAR: Record<TaskStatus, string> = {
  queued: "bg-warning/70",
  running: "bg-accent",
  succeeded: "bg-success",
  failed: "bg-danger",
  cancelled: "bg-subtle",
};
