import { ArrowRightLeft, Check, CircleStop, Loader2, Wrench } from "lucide-react";

import { Badge, Meter } from "../../ui";
import { planItems, turnsTaken, type AgentRun, type PlanItem } from "./api";
import { decisionTone } from "./AgentTimeline";

function Item({ item, live }: { item: PlanItem; live: boolean }) {
  const Icon = item.kind === "delegated" ? ArrowRightLeft : item.kind === "stopped" ? CircleStop : live ? Loader2 : Check;
  return (
    <li className="space-y-1">
      <p className="flex items-start gap-2 text-sm">
        <Icon
          aria-hidden
          className={`mt-0.5 size-3.5 shrink-0 ${live ? "animate-spin text-accent" : item.kind === "stopped" ? "text-warning" : "text-success"}`}
        />
        <span className={live ? "text-fg" : "text-muted"}>{item.text || "Working…"}</span>
      </p>
      {item.calls.length > 0 && (
        <ul aria-label="Tool calls" className="space-y-0.5 pl-5">
          {item.calls.map((call, i) => (
            <li key={`${call.tool}-${i}`} className="flex items-center gap-2 text-xs">
              <Wrench aria-hidden className="size-3 text-subtle" />
              <code className="text-fg">{call.tool}</code>
              <Badge tone={decisionTone(call.decision)}>{call.decision}</Badge>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

/** An L3 investigation as it runs: the agent's plan step by step, each with the tool calls
 * it made, against its step budget. ``live`` marks the latest step as in progress. */
export function AgentProgress({ run, live, label = "Investigation progress" }: { run: AgentRun; live: boolean; label?: string }) {
  const items = planItems(run.steps);
  const taken = turnsTaken(run.steps);
  return (
    <section aria-label={label} className="space-y-2 rounded-md border border-border bg-surface-muted/40 p-3">
      <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted">
        <span>{live ? "Investigating" : "Investigation"}</span>
        {run.max_steps > 0 && (
          <span>
            Step {taken} of {run.max_steps}
          </span>
        )}
      </div>
      {run.max_steps > 0 && <Meter value={Math.min(1, taken / run.max_steps)} label="Steps used" />}
      {items.length === 0 ? (
        <p className="flex items-center gap-2 text-xs text-muted">
          <Loader2 aria-hidden className="size-3.5 animate-spin" /> Planning…
        </p>
      ) : (
        <ol aria-label="Plan" className="space-y-1.5">
          {items.map((item, i) => (
            <Item key={i} item={item} live={live && i === items.length - 1} />
          ))}
        </ol>
      )}
    </section>
  );
}
