/** Shapes of the approvals API (app/routers/approvals.py, harness.governance.approvals). */

export type ApprovalStatus = "pending" | "approved" | "executed" | "failed" | "rejected" | "cancelled" | "expired";

/** A reviewer's opinion (Laya, from P7): advice for the approver, never a decision. */
export interface Verdict {
  reviewer: string;
  outcome: "approve" | "review" | "reject";
  summary: string;
  reasons: string[];
  rules: string[];
  version: string;
  at: string;
}

export interface Outcome {
  call_id: string;
  decision: string;
  reason: string;
  message: string;
}

export interface ApprovalView {
  approval_id: string;
  tool: string;
  tool_version: string;
  arguments: Record<string, unknown>;
  requested_by: string;
  on_behalf_of: string | null;
  requested_at: string;
  expires_at: string;
  status: ApprovalStatus;
  verdict: Verdict | null;
  decided_by: string | null;
  decided_at: string | null;
  note: string;
  outcome: Outcome | null;
  can_decide: boolean;
  can_cancel: boolean;
}

export interface DecisionResult {
  approval: ApprovalView;
  message: string;
}

export const APPROVALS_KEY = ["approvals"] as const;

/** ``agent:analyst`` -> ``analyst (agent)``; people stay as their id. */
export function who(actor: string | null): string {
  if (!actor) return "—";
  const [kind, id] = actor.includes(":") ? actor.split(/:(.*)/s, 2) : ["user", actor];
  return kind === "user" ? (id ?? actor) : `${id ?? actor} (${kind})`;
}
