/** Shapes of the admin API (app/routers/admin.py): policy, tokens, kill switch, audit, tasks. */

export interface PolicyLimit {
  max?: number | null;
  min?: number | null;
  in?: unknown[] | null;
  not_in?: unknown[] | null;
  pattern?: string | null;
}

export interface PolicyRule {
  id: string;
  effect: "allow" | "deny";
  tools: string[];
  roles: string[] | null;
  kinds: string[] | null;
  arguments: Record<string, PolicyLimit>;
  reason: string;
}

export interface ClearRule {
  id: string;
  tools: string[];
  fields: string[];
  roles: string[] | null;
  kinds: string[] | null;
}

export interface PolicyView {
  version: string;
  file: string;
  default: "deny" | "allow";
  document: { version: number; rules: PolicyRule[]; clear: ClearRule[] };
}

export type TokenState = "active" | "expired" | "revoked" | "killed";

export interface TokenView {
  token_id: string;
  principal: string;
  scopes: string[];
  budget_units: number;
  depth: number;
  lineage: string[];
  issued_by: string;
  issued_at: string;
  expires_at: string;
  state: TokenState;
}

export interface KillSwitch {
  engaged: boolean;
  cutoff: string | null;
}

export interface TokensView {
  tokens: TokenView[];
  kill_switch: KillSwitch;
}

export interface AuditEntry {
  entry_id: string;
  at: string;
  actor: string;
  action: string;
  subject: string;
  details: Record<string, unknown>;
  note: string;
}

export type TaskStatus = "queued" | "running" | "succeeded" | "failed" | "cancelled";

export interface BoardStep {
  at: string;
  tool: string;
  decision: string;
  reason: string;
}

export interface BoardNote {
  at: string;
  kind: string;
  text: string;
  data: Record<string, unknown>;
}

export interface BoardTask {
  task_id: string;
  kind: string;
  runs_as: string;
  runs_as_id: string;
  on_behalf_of: string | null;
  parent_task_id: string | null;
  depth: number;
  status: TaskStatus;
  submitted_at: string;
  started_at: string | null;
  finished_at: string | null;
  max_steps: number;
  steps: BoardStep[];
  notes: BoardNote[];
  summary: string;
  error: string | null;
  cancelled_by: string | null;
  last_seq: number;
}

export const POLICY_KEY = ["admin", "policy"] as const;
export const TOKENS_KEY = ["admin", "tokens"] as const;
export const AUDIT_KEY = ["admin", "audit"] as const;

/** A limit as a phrase: ``at most 20``, ``one of a, b``. */
export function describeLimit(limit: PolicyLimit): string {
  const parts: string[] = [];
  if (limit.min != null) parts.push(`at least ${limit.min}`);
  if (limit.max != null) parts.push(`at most ${limit.max}`);
  if (limit.in) parts.push(`one of ${limit.in.map(String).join(", ")}`);
  if (limit.not_in) parts.push(`not ${limit.not_in.map(String).join(", ")}`);
  if (limit.pattern) parts.push(`matches ${limit.pattern}`);
  return parts.join("; ");
}

// ------------------------------------------------------------------ skills (P9.9)

export type SkillStatus = "candidate" | "active" | "retired" | "rolled_back" | "withdrawn";

export interface SkillVersionView {
  version: string;
  content_hash: string;
  description: string;
  status: SkillStatus;
  registered_at: string;
  registered_by: string;
  activated_at: string | null;
  retired_at: string | null;
  eval_scores: Record<string, number>;
  evaluated_at: string | null;
  eval_run: string;
}

export interface SkillView {
  name: string;
  /** The active version's number. */
  active: string | null;
  /** ``name@version`` the API's pipeline and agents use now; null when no slot uses it. */
  in_use: string | null;
  /** Newest registered first. */
  versions: SkillVersionView[];
}

export interface SkillsView {
  promote_metric: string;
  promote_tolerance: number;
  skills: SkillView[];
}

export interface SkillContent extends SkillVersionView {
  name: string;
  content: string;
}

export const SKILLS_KEY = ["admin", "skills"] as const;
