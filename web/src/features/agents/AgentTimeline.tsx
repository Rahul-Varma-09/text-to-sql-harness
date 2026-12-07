import { ArrowRightLeft, CircleStop, Lightbulb, ListChecks, Wrench } from "lucide-react";

import { useConfig } from "../../config";
import { Badge, formatTime, type Tone } from "../../ui";
import type { BoardTask } from "../admin/api";
import { timeline, wentThrough } from "./api";

const NOTE_ICON = { plan: ListChecks, delegated: ArrowRightLeft, stopped: CircleStop, finding: Lightbulb } as const;
const NOTE_TONE: Record<string, Tone> = { plan: "accent", delegated: "neutral", stopped: "warning", finding: "success" };

export const decisionTone = (decision: string): Tone =>
  decision === "allowed" ? "success" : decision === "held" ? "warning" : "danger";

/** A task's notes and tool calls, in the order they happened. */
export function AgentTimeline({ task, label = "Steps" }: { task: Pick<BoardTask, "notes" | "steps">; label?: string }) {
  const { ui } = useConfig();
  const entries = timeline(task);
  if (!entries.length) return <p className="text-xs text-muted">No steps yet.</p>;
  return (
    <ol aria-label={label} className="space-y-1.5 text-sm">
      {entries.map((entry, i) => {
        if (entry.kind === "note") {
          const Icon = NOTE_ICON[entry.note.kind as keyof typeof NOTE_ICON] ?? ListChecks;
          return (
            <li key={`n-${entry.at}-${i}`} className="flex items-start gap-2">
              <Icon aria-hidden className="mt-0.5 size-3.5 shrink-0 text-subtle" />
              <Badge tone={NOTE_TONE[entry.note.kind] ?? "neutral"}>{entry.note.kind}</Badge>
              <span className="min-w-0 flex-1 text-fg">{entry.note.text}</span>
              <time dateTime={entry.at} className="shrink-0 text-xs text-subtle">
                {formatTime(entry.at, ui.defaultLocale)}
              </time>
            </li>
          );
        }
        const { step } = entry;
        return (
          <li key={`c-${entry.at}-${i}`} className="flex items-start gap-2 pl-5 text-xs">
            <Wrench aria-hidden className="mt-0.5 size-3.5 shrink-0 text-subtle" />
            <code className="text-fg">{step.tool}</code>
            <Badge tone={decisionTone(step.decision)} dot>
              {step.decision}
            </Badge>
            {!wentThrough(step.decision) && step.reason && <span className="text-muted">{step.reason}</span>}
          </li>
        );
      })}
    </ol>
  );
}
