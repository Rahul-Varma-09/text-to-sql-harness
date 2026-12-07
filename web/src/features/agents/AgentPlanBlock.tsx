import { Bot } from "lucide-react";
import { useState } from "react";

import { useConfig } from "../../config";
import { Badge, Button, formatCount } from "../../ui";
import type { InvestigationEvent } from "../chat/types";
import type { AgentRun } from "./api";
import { AgentProgress } from "./AgentProgress";
import { AgentTrace } from "./AgentTrace";

/** The ``agent_plan`` answer block: how an L3 answer was investigated. */
export interface AgentPlanData {
  readonly investigation: InvestigationEvent;
  /** The steps the stream showed while it ran; absent for a reopened conversation. */
  readonly run: AgentRun | null;
}

/** How an L3 answer came about: the steps and tools the agent used, whether it stopped
 * early, and the full trace (plan, calls, delegations) from the task board on request. */
export function AgentPlanBlock({ data }: { data: AgentPlanData }) {
  const { ui } = useConfig();
  const [trace, setTrace] = useState(false);
  const inv = data.investigation;
  const failed = new Set(inv.failed_tools ?? []);
  const tools = [...new Set(inv.tools)];
  const tokens = (inv.input_tokens ?? 0) + (inv.output_tokens ?? 0);
  const steps = `${inv.steps} ${inv.steps === 1 ? "step" : "steps"}${data.run?.max_steps ? ` of ${data.run.max_steps}` : ""}`;
  return (
    <section aria-label="How this was investigated" className="space-y-3 rounded-md border border-border p-3">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <Bot aria-hidden className="size-4 text-accent" />
        <span className="font-medium text-fg">Investigated in {steps}</span>
        {inv.partial ? <Badge tone="warning">stopped early</Badge> : <Badge tone="success">finished</Badge>}
        {tokens > 0 && <span className="text-xs text-muted">{formatCount(tokens, ui.defaultLocale)} tokens</span>}
      </div>
      {inv.partial && inv.stopped && (
        <p className="text-xs text-muted">It stopped early: {inv.stopped}.</p>
      )}
      {tools.length > 0 && (
        <ul aria-label="Tools used" className="flex flex-wrap gap-1.5">
          {tools.map((tool) => (
            <li key={tool}>
              <Badge tone={failed.has(tool) ? "danger" : "neutral"}>
                <code>{tool}</code>
                {failed.has(tool) && <span className="sr-only"> (a call failed or was refused)</span>}
              </Badge>
            </li>
          ))}
        </ul>
      )}
      {data.run && data.run.steps.length > 0 && (
        <details>
          <summary className="cursor-pointer text-xs text-subtle hover:text-muted">The plan, step by step</summary>
          <div className="mt-2">
            <AgentProgress run={data.run} live={false} label="The plan the agent followed" />
          </div>
        </details>
      )}
      <div>
        <Button size="sm" aria-expanded={trace} onClick={() => setTrace((open) => !open)}>
          {trace ? "Hide the trace" : "Show the trace"}
        </Button>
        {trace && (
          <div className="mt-3">
            <AgentTrace taskId={inv.task_id} />
          </div>
        )}
      </div>
    </section>
  );
}
