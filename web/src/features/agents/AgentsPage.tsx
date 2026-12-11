/**
 * Agents: who the agents are and what they are doing — a card per agent (busy or idle, its
 * runs, skill and budgets) and a timeline of their tasks, one lane per agent, live from the
 * task board's stream. Picking a task shows its steps.
 */
import { useQuery } from "@tanstack/react-query";
import { Bot, Radio } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import {
  Alert,
  Badge,
  Card,
  cx,
  EmptyState,
  errorText,
  formatTime,
  KeyValues,
  Loading,
  PageHeader,
  Segmented,
  StatTile,
  StatusBadge,
} from "../../ui";
import type { BoardTask } from "../admin/api";
import { who } from "../approvals/api";
import { AgentTimeline } from "./AgentTimeline";
import { useTaskBoard, type Connection } from "./board";
import {
  duration,
  kindName,
  lanes,
  ROSTER_KEY,
  stats,
  STATUS_BAR,
  ticks,
  WINDOWS,
  windowOf,
  type AgentCard,
  type AgentRoster,
  type Bar,
  type WindowKey,
} from "./roster";

const CONNECTION: Record<
  Connection,
  { label: string; tone: "success" | "warning" | "neutral" }
> = {
  connecting: { label: "Connecting", tone: "neutral" },
  live: { label: "Live", tone: "success" },
  lost: { label: "Reconnecting", tone: "warning" },
};

function useNow(everyMs: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), everyMs);
    return () => clearInterval(timer);
  }, [everyMs]);
  return now;
}

function AgentSummary({
  agent,
  tasks,
  from,
  locale,
}: {
  agent: AgentCard;
  tasks: BoardTask[];
  from: number;
  locale: string;
}) {
  const s = stats(tasks, from);
  const state = s.running
    ? { label: `Working · ${s.running}`, tone: "accent" as const }
    : s.queued
      ? { label: `Queued · ${s.queued}`, tone: "warning" as const }
      : { label: "Idle", tone: "neutral" as const };
  const b = agent.budget;
  return (
    <article
      aria-label={agent.name}
      className="flex flex-col gap-3 rounded-xl border border-border bg-surface p-4 shadow-sm"
    >
      <header className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <span
            aria-hidden
            className="grid size-9 shrink-0 place-items-center rounded-lg bg-accent-soft text-accent"
          >
            <Bot className="size-[18px]" />
          </span>
          <div className="min-w-0">
            <h2 className="truncate text-sm font-semibold text-fg">
              {agent.name}
            </h2>
            <code className="block truncate text-[11px] text-subtle">
              {agent.skill}
            </code>
          </div>
        </div>
        <Badge tone={state.tone} dot>
          {state.label}
        </Badge>
      </header>
      <p className="line-clamp-2 text-[13px] leading-5 text-muted">
        {agent.description}
      </p>
      <dl className="grid grid-cols-3 gap-2 text-center">
        {[
          ["Runs", String(s.finished)],
          [
            "Succeeded",
            s.finished
              ? `${Math.round((s.succeeded / s.finished) * 100)}%`
              : "—",
          ],
          ["Median", s.medianMs === null ? "—" : duration(s.medianMs)],
        ].map(([label, value]) => (
          <div key={label} className="rounded-lg bg-surface-muted px-2 py-1.5">
            <dt className="text-[11px] text-subtle">{label}</dt>
            <dd data-numeric className="text-sm font-semibold text-fg">
              {value}
            </dd>
          </div>
        ))}
      </dl>
      <footer className="mt-auto space-y-1 text-xs text-subtle">
        <p>
          Last run{" "}
          {s.lastAt
            ? formatTime(new Date(s.lastAt).toISOString(), locale)
            : "never"}
          {agent.delegates.length > 0 &&
            ` · delegates to ${agent.delegates.map(kindName).join(", ")}`}
        </p>
        <p>
          Budget: {b.max_steps} steps · {duration(b.deadline_s * 1000)} ·{" "}
          {b.tool_units} tool units · {agent.tools.length} tools
        </p>
      </footer>
    </article>
  );
}

function barLabel(bar: Bar, name: string, locale: string): string {
  const time = new Intl.DateTimeFormat(locale, { timeStyle: "short" });
  const start = bar.startedAt ?? bar.queuedAt;
  const span = bar.open
    ? `since ${time.format(start)}`
    : `${time.format(start)} to ${time.format(bar.endAt)}`;
  return `${name} task, ${bar.task.status}, ${span}, ${duration(bar.endAt - start)}`;
}

function Timeline({
  tasks,
  agents,
  from,
  to,
  selected,
  onSelect,
}: {
  tasks: BoardTask[];
  agents: AgentCard[];
  from: number;
  to: number;
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const { ui } = useConfig();
  const span = to - from;
  const pct = (t: number) =>
    ((Math.min(Math.max(t, from), to) - from) / span) * 100;
  const placed = lanes(tasks, agents, from, to);
  const marks = ticks(from, to);
  const fmt = new Intl.DateTimeFormat(
    ui.defaultLocale,
    span > 86_400_000
      ? { day: "numeric", month: "short", hour: "2-digit" }
      : { timeStyle: "short" },
  );
  return (
    <div className="space-y-2">
      <div className="grid grid-cols-[9rem_minmax(0,1fr)] gap-3">
        <span />
        <div
          aria-hidden
          className="relative h-5 border-b border-border text-[11px] text-subtle"
        >
          {marks.map((t) => (
            <span
              key={t}
              className="absolute -translate-x-1/2 whitespace-nowrap"
              style={{ left: `${pct(t)}%` }}
            >
              {fmt.format(t)}
            </span>
          ))}
        </div>
      </div>
      {placed.map((lane) => (
        <div
          key={lane.kind}
          role="group"
          aria-label={`${lane.name} lane`}
          className="grid grid-cols-[9rem_minmax(0,1fr)] items-start gap-3"
        >
          <span className="truncate pt-1.5 text-sm font-medium text-fg">
            {lane.name}
          </span>
          <div className="relative rounded-md bg-surface-muted/60">
            {marks.map((t) => (
              <span
                key={t}
                aria-hidden
                className="absolute inset-y-0 w-px bg-border"
                style={{ left: `${pct(t)}%` }}
              />
            ))}
            <span
              aria-hidden
              className="absolute inset-y-0 right-0 w-0.5 bg-accent/50"
            />
            {lane.rows.length === 0 ? (
              <p className="px-2 py-1.5 text-xs text-subtle">
                No tasks in this window
              </p>
            ) : (
              lane.rows.map((row, r) => (
                <div key={r} className="relative h-8">
                  {row.map((bar) => {
                    const left = pct(bar.queuedAt);
                    const width = Math.max(pct(bar.endAt) - left, 0.6);
                    const queued =
                      bar.startedAt === null
                        ? 100
                        : Math.min(
                            100,
                            ((pct(bar.startedAt) - left) / width) * 100,
                          );
                    const active = selected === bar.task.task_id;
                    return (
                      <button
                        key={bar.task.task_id}
                        type="button"
                        aria-label={barLabel(bar, lane.name, ui.defaultLocale)}
                        aria-pressed={active}
                        title={
                          bar.task.summary || bar.task.error || bar.task.status
                        }
                        onClick={() => onSelect(bar.task.task_id)}
                        className={cx(
                          "absolute top-1.5 flex h-5 overflow-hidden rounded-sm shadow-xs transition",
                          "focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/50",
                          active ? "ring-2 ring-fg/70" : "hover:brightness-110",
                        )}
                        style={{ left: `${left}%`, width: `${width}%` }}
                      >
                        {queued > 0 && (
                          <span
                            aria-hidden
                            className="h-full bg-warning/40"
                            style={{ width: `${queued}%` }}
                          />
                        )}
                        <span
                          aria-hidden
                          className={cx(
                            "h-full flex-1",
                            STATUS_BAR[bar.task.status],
                            bar.task.status === "running" && "animate-pulse",
                          )}
                        />
                      </button>
                    );
                  })}
                </div>
              ))
            )}
          </div>
        </div>
      ))}
      <div className="flex flex-wrap gap-x-4 gap-y-1 pt-2 pl-[calc(9rem+0.75rem)] text-xs text-muted">
        {(
          ["queued", "running", "succeeded", "failed", "cancelled"] as const
        ).map((status) => (
          <span key={status} className="inline-flex items-center gap-1.5">
            <span
              aria-hidden
              className={cx(
                "size-2.5 rounded-sm",
                status === "queued" ? "bg-warning/40" : STATUS_BAR[status],
              )}
            />
            {status}
          </span>
        ))}
      </div>
    </div>
  );
}

function TaskPanel({
  task,
  all,
  now,
  onSelect,
}: {
  task: BoardTask;
  all: BoardTask[];
  now: number;
  onSelect: (id: string) => void;
}) {
  const { ui } = useConfig();
  const children = all.filter((t) => t.parent_task_id === task.task_id);
  const parent = all.find((t) => t.task_id === task.parent_task_id);
  const start = task.started_at ?? task.submitted_at;
  const end = task.finished_at ? Date.parse(task.finished_at) : now;
  const link = (t: BoardTask) => (
    <button
      key={t.task_id}
      type="button"
      className="text-accent hover:underline"
      onClick={() => onSelect(t.task_id)}
    >
      {kindName(t.kind)} ({t.status})
    </button>
  );
  return (
    <Card
      title={kindName(task.kind)}
      label="Task detail"
      description={task.task_id}
    >
      <div className="grid gap-6 lg:grid-cols-2">
        <div className="space-y-4">
          <KeyValues
            items={[
              ["Status", <StatusBadge key="s" status={task.status} />],
              ["For", who(task.on_behalf_of)],
              ["Submitted", formatTime(task.submitted_at, ui.defaultLocale)],
              [
                "Ran for",
                task.started_at
                  ? duration(end - Date.parse(start))
                  : "not started",
              ],
              [
                "Steps",
                `${task.notes.filter((n) => n.kind === "plan").length} of ${task.max_steps}`,
              ],
              ["Tool calls", String(task.steps.length)],
              ...(parent ? [["Delegated by", link(parent)] as const] : []),
              ...(children.length
                ? [
                    [
                      "Delegated to",
                      <span key="c" className="flex flex-wrap gap-2">
                        {children.map(link)}
                      </span>,
                    ] as const,
                  ]
                : []),
            ]}
          />
          {task.summary && <p className="text-sm text-fg">{task.summary}</p>}
          {task.error && <Alert>{task.error}</Alert>}
        </div>
        <AgentTimeline task={task} />
      </div>
    </Card>
  );
}

export function AgentsPage() {
  const api = useApi();
  const { ui } = useConfig();
  const roster = useQuery({
    queryKey: ROSTER_KEY,
    queryFn: () => api.getJson<AgentRoster>("admin", "agents"),
  });
  const { tasks, connection } = useTaskBoard();
  const [window, setWindow] = useState<WindowKey>("6h");
  const [selected, setSelected] = useState<string | null>(null);
  const now = useNow(ui.pollIntervalMs);
  const span = windowOf(window).ms;
  const to = Math.max(
    now,
    ...tasks.map((t) =>
      Date.parse(t.finished_at ?? t.started_at ?? t.submitted_at),
    ),
  );
  const from = to - span;
  const agents = useMemo(() => roster.data?.agents ?? [], [roster.data]);
  const inWindow = tasks.filter(
    (t) => !t.finished_at || Date.parse(t.finished_at) >= from,
  );
  const done = inWindow.filter((t) => t.finished_at);
  const picked = tasks.find((t) => t.task_id === selected) ?? null;
  const live = CONNECTION[connection];
  return (
    <section className="space-y-6">
      <PageHeader
        title="Agents"
        description="What each agent is doing, and a timeline of their tasks. Pick a task to see its plan and tool calls."
        actions={
          <Badge tone={live.tone} dot>
            <Radio aria-hidden className="size-3" />
            {live.label}
          </Badge>
        }
      >
        <Segmented
          label="Window"
          value={window}
          options={WINDOWS.map((w) => ({ value: w.value, label: w.label }))}
          onChange={setWindow}
        />
      </PageHeader>
      {roster.isError && <Alert>{errorText(roster.error)}</Alert>}
      {roster.isPending && <Loading>Loading agents…</Loading>}
      <div
        role="group"
        aria-label="Summary"
        className="grid grid-cols-2 gap-3 md:grid-cols-4"
      >
        <StatTile
          label="Running now"
          value={tasks.filter((t) => t.status === "running").length}
          tone="accent"
        />
        <StatTile
          label="Queued"
          value={tasks.filter((t) => t.status === "queued").length}
          tone="warning"
        />
        <StatTile
          label="Succeeded"
          value={done.filter((t) => t.status === "succeeded").length}
          tone="success"
          hint={`in ${windowOf(window).label}`}
        />
        <StatTile
          label="Failed"
          value={done.filter((t) => t.status === "failed").length}
          tone={done.some((t) => t.status === "failed") ? "danger" : "neutral"}
          hint={`in ${windowOf(window).label}`}
        />
      </div>
      {agents.length > 0 && (
        <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
          {agents.map((agent) => (
            <AgentSummary
              key={agent.kind}
              agent={agent}
              tasks={tasks.filter((t) => t.kind === agent.kind)}
              from={from}
              locale={ui.defaultLocale}
            />
          ))}
        </div>
      )}
      <Card
        title="Timeline"
        description={
          roster.data
            ? `Up to the newest ${roster.data.board_size} tasks · ${roster.data.max_concurrent} run at once in process`
            : undefined
        }
      >
        {roster.data && agents.length === 0 && tasks.length === 0 ? (
          <EmptyState icon={Bot} title="No agents registered" />
        ) : (
          <Timeline
            tasks={tasks}
            agents={agents}
            from={from}
            to={to}
            selected={selected}
            onSelect={setSelected}
          />
        )}
      </Card>
      {picked && <TaskPanel task={picked} all={tasks} now={to} onSelect={setSelected} />}
    </section>
  );
}
