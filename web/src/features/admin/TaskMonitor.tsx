import { Activity } from "lucide-react";
import { useState } from "react";

import { useConfig } from "../../config";
import { Alert, Card, EmptyState, formatTime, KeyValues, ScrollRegion, Segmented, StatusBadge, table } from "../../ui";
import { who } from "../approvals/api";
import { AgentTimeline } from "../agents/AgentTimeline";
import { useTaskBoard, type Connection } from "../agents/board";
import type { BoardTask, TaskStatus } from "./api";

type Filter = "all" | "active" | "done";

const ACTIVE: ReadonlySet<TaskStatus> = new Set(["queued", "running"]);
const FILTERS: readonly { value: Filter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "active", label: "Active" },
  { value: "done", label: "Finished" },
];

function TaskDetail({ task }: { task: BoardTask }) {
  const { ui } = useConfig();
  return (
    <Card title={task.kind} label="Task detail" description={task.task_id}>
      <div className="space-y-4">
        <KeyValues
          items={[
            ["Status", <StatusBadge key="s" status={task.status} />],
            ["Runs as", who(task.runs_as)],
            ["For", task.on_behalf_of ?? "—"],
            ["Parent", task.parent_task_id ?? "—"],
            ["Started", formatTime(task.started_at, ui.defaultLocale)],
            ["Finished", formatTime(task.finished_at, ui.defaultLocale)],
          ]}
        />
        {task.summary && <p className="text-sm text-fg">{task.summary}</p>}
        {task.error && <Alert>{task.error}</Alert>}
        <section aria-label="Steps" className="space-y-1.5">
          <h3 className="text-sm font-medium text-fg">
            Steps ({task.steps.length} {task.steps.length === 1 ? "tool call" : "tool calls"}, {task.max_steps} steps allowed)
          </h3>
          <AgentTimeline task={task} label="Notes and tool calls" />
        </section>
      </div>
    </Card>
  );
}

const CONNECTION_LABEL: Record<Connection, string> = {
  connecting: "Connecting…",
  live: "Live",
  lost: "Connection lost; reconnecting",
};

export function TaskMonitor() {
  const { ui } = useConfig();
  const { tasks, connection } = useTaskBoard();
  const [filter, setFilter] = useState<Filter>("all");
  const [selected, setSelected] = useState<string | null>(null);
  const shown = tasks.filter((t) =>
    filter === "all" ? true : filter === "active" ? ACTIVE.has(t.status) : !ACTIVE.has(t.status),
  );
  const current = tasks.find((t) => t.task_id === selected) ?? null;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Segmented<Filter> label="Show" value={filter} options={FILTERS} onChange={setFilter} />
        <p role="status" className="flex items-center gap-1.5 text-xs text-muted">
          <Activity aria-hidden className={`size-3.5 ${connection === "live" ? "text-success" : "text-warning"}`} />
          {CONNECTION_LABEL[connection]}
        </p>
      </div>
      {shown.length === 0 ? (
        <Card>
          <EmptyState icon={Activity} title={connection === "live" ? "No tasks" : "Waiting for the board"}>
            Tasks appear here as agents and scheduled jobs run them.
          </EmptyState>
        </Card>
      ) : (
        <div className="grid gap-6 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
          <Card flush label="Tasks">
            <ScrollRegion label="Tasks table">
              <table aria-label="Tasks" className={table.table}>
                <thead className={table.head}>
                  <tr>
                    <th className={table.th}>Task</th>
                    <th className={table.th}>Runs as</th>
                    <th className={table.th}>Status</th>
                    <th className={`${table.th} text-right`}>Steps</th>
                    <th className={table.th}>Submitted</th>
                  </tr>
                </thead>
                <tbody>
                  {shown.map((t) => (
                    <tr key={t.task_id} className={`${table.row} ${t.task_id === selected ? "bg-accent-soft/60" : ""}`}>
                      <th scope="row" className={`${table.td} text-left font-normal`}>
                        <button
                          type="button"
                          className="font-mono text-xs text-accent hover:underline"
                          aria-pressed={t.task_id === selected}
                          onClick={() => setSelected(t.task_id)}
                        >
                          {t.kind}
                        </button>
                        {t.notes.length > 0 && (
                          <span className="block max-w-xs truncate text-xs text-muted">{t.notes[t.notes.length - 1]?.text}</span>
                        )}
                      </th>
                      <td className={table.td}>{who(t.runs_as)}</td>
                      <td className={table.td}>
                        <StatusBadge status={t.status} />
                      </td>
                      <td className={table.num}>
                        {t.steps.length}/{t.max_steps}
                      </td>
                      <td className={table.td}>{formatTime(t.submitted_at, ui.defaultLocale)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </ScrollRegion>
          </Card>
          {current ? (
            <TaskDetail task={current} />
          ) : (
            <Card>
              <p className="text-sm text-muted">Choose a task to see its notes and tool calls.</p>
            </Card>
          )}
        </div>
      )}
    </div>
  );
}
