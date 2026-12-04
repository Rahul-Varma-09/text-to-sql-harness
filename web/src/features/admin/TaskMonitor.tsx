import { Activity } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import { Alert, Badge, Card, EmptyState, formatTime, KeyValues, ScrollRegion, Segmented, StatusBadge, table } from "../../ui";
import { who } from "../approvals/api";
import { readSse } from "../chat/stream";
import type { BoardTask, TaskStatus } from "./api";

type Connection = "connecting" | "live" | "lost";
type Filter = "all" | "active" | "done";

const ACTIVE: ReadonlySet<TaskStatus> = new Set(["queued", "running"]);
const FILTERS: readonly { value: Filter; label: string }[] = [
  { value: "all", label: "All" },
  { value: "active", label: "Active" },
  { value: "done", label: "Finished" },
];

/**
 * The task board, live: one POST stream from the admin API (``snapshot`` first, then a
 * ``task`` event per change). A dropped stream reconnects after UI_POLL_INTERVAL_MS and the
 * snapshot that opens the new stream replaces what was shown, so nothing is missed.
 */
function useTaskBoard(): { tasks: BoardTask[]; connection: Connection } {
  const api = useApi();
  const { ui } = useConfig();
  const [tasks, setTasks] = useState<Map<string, BoardTask>>(new Map());
  const [connection, setConnection] = useState<Connection>("connecting");

  useEffect(() => {
    const abort = new AbortController();
    let retry: ReturnType<typeof setTimeout> | undefined;

    const connect = async () => {
      try {
        const response = await api.stream("admin", "tasks/stream", {}, abort.signal);
        if (!response.body) throw new Error("no body");
        for await (const message of readSse(response.body)) {
          if (message.event === "snapshot") {
            const snapshot = JSON.parse(message.data) as BoardTask[];
            setTasks(new Map(snapshot.map((t) => [t.task_id, t])));
            setConnection("live");
          } else if (message.event === "task") {
            const task = JSON.parse(message.data) as BoardTask;
            setTasks((current) => new Map(current).set(task.task_id, task));
          }
        }
        if (!abort.signal.aborted) throw new Error("the stream ended");
      } catch {
        if (abort.signal.aborted) return;
        setConnection("lost");
        retry = setTimeout(() => void connect(), ui.pollIntervalMs);
      }
    };
    void connect();
    return () => {
      abort.abort();
      clearTimeout(retry);
    };
  }, [api, ui.pollIntervalMs]);

  const sorted = useMemo(
    () => [...tasks.values()].sort((a, b) => b.submitted_at.localeCompare(a.submitted_at)),
    [tasks],
  );
  return { tasks: sorted, connection };
}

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
        <section aria-label="Notes" className="space-y-1.5">
          <h3 className="text-sm font-medium text-fg">Notes</h3>
          {task.notes.length === 0 ? (
            <p className="text-xs text-muted">None yet.</p>
          ) : (
            <ol className="space-y-1 text-sm">
              {task.notes.map((note, i) => (
                <li key={`${note.at}-${i}`} className="flex gap-2">
                  <Badge tone={note.kind === "finding" ? "success" : note.kind === "plan" ? "accent" : "neutral"}>
                    {note.kind}
                  </Badge>
                  <span className="text-fg">{note.text}</span>
                </li>
              ))}
            </ol>
          )}
        </section>
        <section aria-label="Tool calls" className="space-y-1.5">
          <h3 className="text-sm font-medium text-fg">
            Tool calls ({task.steps.length} of {task.max_steps})
          </h3>
          <ol className="space-y-1 text-xs">
            {task.steps.map((step, i) => (
              <li key={`${step.at}-${i}`} className="flex gap-2">
                <code className="text-fg">{step.tool}</code>
                <StatusBadge status={step.decision === "allowed" ? "succeeded" : "failed"} label={step.decision} />
                {step.reason !== "ok" && <span className="text-muted">{step.reason}</span>}
              </li>
            ))}
          </ol>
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
