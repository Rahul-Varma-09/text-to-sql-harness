import { useQuery } from "@tanstack/react-query";

import { useApi } from "../../api";
import { Alert, errorText, Loading, StatusBadge, subPath } from "../../ui";
import { who } from "../approvals/api";
import type { BoardTask } from "../admin/api";
import { traceKey, type TaskTrace } from "./api";
import { AgentTimeline } from "./AgentTimeline";

function TaskSection({ task, child }: { task: BoardTask; child: boolean }) {
  return (
    <section aria-label={`${child ? "Delegated task" : "Task"} ${task.kind}`} className={child ? "border-l-2 border-border pl-3" : ""}>
      <div className="mb-2 flex flex-wrap items-center gap-2 text-xs text-muted">
        <code className="text-fg">{task.kind}</code>
        <StatusBadge status={task.status} />
        <span>
          {task.steps.length} {task.steps.length === 1 ? "tool call" : "tool calls"} · {task.max_steps} steps allowed
        </span>
        <span>runs as {who(task.runs_as)}</span>
      </div>
      <AgentTimeline task={task} label={`Steps of ${task.kind}`} />
      {task.error && <p className="mt-2 text-xs text-danger">{task.error}</p>}
    </section>
  );
}

/** The whole trace of an agent task, read when asked: its plan, tool calls, and what it
 * delegated, from the task board (it may have dropped off a busy board: then it's gone). */
export function AgentTrace({ taskId }: { taskId: string }) {
  const api = useApi();
  const trace = useQuery({
    queryKey: traceKey(taskId),
    queryFn: () => api.getJson<TaskTrace>("ask", subPath("tasks", taskId)),
  });
  if (trace.isError) return <Alert>{errorText(trace.error)}</Alert>;
  if (!trace.data) return <Loading>Loading the trace…</Loading>;
  return (
    <div className="space-y-4">
      <TaskSection task={trace.data.task} child={false} />
      {trace.data.children.map((c) => (
        <TaskSection key={c.task_id} task={c} child />
      ))}
    </div>
  );
}
