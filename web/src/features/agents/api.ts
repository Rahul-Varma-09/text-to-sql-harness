/**
 * Agents in the web app (P9.9): an L3 investigation's live steps from the ask stream, and the
 * trace of the task it ran as, read from the task board at ``ROUTE_ASK/tasks/<id>``.
 */
import type { BoardNote, BoardStep, BoardTask } from "../admin/api";

/** A step of an investigation as the ask stream reports it (``agent_step`` events). */
export interface AgentStepEvent {
  readonly type: "agent_step";
  readonly task_id: string;
  readonly kind: "started" | "plan" | "tool" | "delegated" | "stopped";
  readonly text: string;
  readonly tool: string | null;
  readonly decision: string | null;
  readonly max_steps: number;
}

/** An investigation's progress in a chat turn, folded from its ``agent_step`` events. */
export interface AgentRun {
  readonly task_id: string;
  readonly max_steps: number;
  readonly steps: readonly AgentStepEvent[];
}

export function foldAgentStep(run: AgentRun | null, event: AgentStepEvent): AgentRun {
  if (event.kind === "started") return { task_id: event.task_id, max_steps: event.max_steps, steps: run?.steps ?? [] };
  const base = run ?? { task_id: event.task_id, max_steps: 0, steps: [] };
  return { ...base, steps: [...base.steps, event] };
}

/** A turn of the agent's plan and the tool calls it made in that turn. */
export interface PlanItem {
  readonly kind: "plan" | "delegated" | "stopped";
  readonly text: string;
  readonly calls: readonly { readonly tool: string; readonly decision: string }[];
}

/** The steps as the progress view lists them: each note, with the calls that followed it. */
export function planItems(steps: readonly AgentStepEvent[]): PlanItem[] {
  const items: { kind: PlanItem["kind"]; text: string; calls: { tool: string; decision: string }[] }[] = [];
  for (const step of steps) {
    if (step.kind === "tool") {
      const call = { tool: step.tool ?? "", decision: step.decision ?? "" };
      const last = items.at(-1);
      if (last) last.calls.push(call);
      else items.push({ kind: "plan", text: "", calls: [call] });
    } else if (step.kind !== "started") {
      items.push({ kind: step.kind, text: step.text, calls: [] });
    }
  }
  return items;
}

/** How many turns the agent has taken: one plan note each. */
export const turnsTaken = (steps: readonly AgentStepEvent[]) => steps.filter((s) => s.kind === "plan").length;

/** Calls that went through (or wait for a person); the rest were refused or failed. */
export const wentThrough = (decision: string) => decision === "allowed" || decision === "held";

export type TimelineEntry =
  | { readonly kind: "note"; readonly at: string; readonly note: BoardNote }
  | { readonly kind: "call"; readonly at: string; readonly step: BoardStep };

/** A task's notes and tool calls in the order they happened (a note before the call it led to). */
export function timeline(task: Pick<BoardTask, "notes" | "steps">): TimelineEntry[] {
  const notes: TimelineEntry[] = task.notes.map((note) => ({ kind: "note", at: note.at, note }));
  const calls: TimelineEntry[] = task.steps.map((step) => ({ kind: "call", at: step.at, step }));
  // a stable sort keeps each list's own order; at the same time a note comes first
  return [...notes, ...calls].sort((a, b) => a.at.localeCompare(b.at));
}

/** ``ROUTE_ASK/tasks/<id>``: the task an L3 answer ran as, with the tasks it delegated to. */
export interface TaskTrace {
  readonly task: BoardTask;
  readonly children: readonly BoardTask[];
}

export const traceKey = (taskId: string) => ["agents", "trace", taskId] as const;
