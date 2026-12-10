/** Shapes of the semantic store API (app/routers/semantic.py, harness.core.semantic_model). */

import { ApiError } from "../../api";

export type DimensionType = "string" | "number" | "time" | "boolean";
export type Aggregation =
  "count" | "count_distinct" | "sum" | "avg" | "min" | "max";
export type Cardinality = "many_to_one" | "one_to_one" | "one_to_many";
export type MetricFormat = "number" | "currency" | "percent";
export type Scalar = string | number | boolean | null;

export interface Dimension {
  name: string;
  column: string;
  type: DimensionType;
  description: string;
  synonyms: string[];
}

export interface MetricFilter {
  dimension: string;
  op: string;
  values: Scalar[];
}

export interface Metric {
  name: string;
  aggregation: Aggregation;
  column: string | null;
  filters: MetricFilter[];
  description: string;
  synonyms: string[];
  format: MetricFormat;
  certified: boolean;
}

export interface JoinKey {
  column: string;
  to_column: string;
}

export interface Join {
  to: string;
  keys: JoinKey[];
  relationship: Cardinality;
}

export interface Entity {
  name: string;
  source: string;
  table: string;
  domain: string;
  primary_key: string;
  description: string;
  synonyms: string[];
  dimensions: Dimension[];
  metrics: Metric[];
  joins: Join[];
}

export interface Vocabulary {
  terms: Record<string, string>;
}

export interface SemanticModel {
  entities: Entity[];
  vocabulary: Vocabulary;
}

export interface Issue {
  severity: "error" | "warning";
  code: string;
  entity: string | null;
  member: string | null;
  message: string;
}

/** A save went through; what validation still flags (warnings only). */
export interface Saved {
  warnings: Issue[];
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

/** What a rebuild of the retrieval indexes did (IndexRebuild in harness/semantic/cards.py). */
export interface IndexRebuild {
  cards: {
    cards: number;
    embedded: number;
    removed: number;
    by_kind: Record<string, number>;
  };
  values: {
    columns: number;
    values: number;
    embedded: number;
    removed: number;
  } | null;
}

/** Where the latest index refresh stands (IndexStatus in app/index_status.py). */
export interface IndexStatus {
  state: "idle" | "queued" | "running" | "done" | "failed";
  stage: string;
  done: number;
  total: number;
  percent: number;
  values: boolean;
  started_at: string | null;
  finished_at: string | null;
  result: IndexRebuild | null;
  error: string;
}

export const isBusy = (status: IndexStatus | undefined) =>
  status?.state === "queued" || status?.state === "running";

export function rebuildSummary(result: IndexRebuild | null): string {
  if (!result)
    return "The indexes are up to date; the Cube model was regenerated.";
  const values = result.values
    ? `; ${result.values.embedded} new of ${result.values.values} values embedded`
    : "";
  const { cards, embedded } = result.cards;
  const changed =
    embedded === 0
      ? `All ${cards} cards were already up to date`
      : embedded === cards
        ? `${cards} cards embedded`
        : `${embedded} of ${cards} cards embedded (the rest were unchanged)`;
  return `${changed}${values}; the Cube model regenerated.`;
}

/** A metric picked for certifying in bulk: ``entity.metric``. */
export const metricRef = (entity: string, metric: string) =>
  `${entity}.${metric}`;

export const MODEL_KEY = ["semantic", "model"] as const;
export const INDEX_KEY = ["semantic", "index"] as const;
export const ISSUES_KEY = ["semantic", "issues"] as const;
export const auditKey = (subject: string) =>
  ["semantic", "audit", subject] as const;

/** The members a metric filter may compare with (FilterOp in harness.core.query_ir). */
export const FILTER_OPS = [
  "equals",
  "not_equals",
  "in",
  "not_in",
  "gt",
  "gte",
  "lt",
  "lte",
  "between",
  "contains",
  "is_set",
  "is_not_set",
] as const;

const OP_TEXT: Record<string, string> = {
  equals: "=",
  not_equals: "≠",
  in: "in",
  not_in: "not in",
  gt: ">",
  gte: "≥",
  lt: "<",
  lte: "≤",
  between: "between",
  contains: "contains",
  is_set: "is set",
  is_not_set: "is not set",
};

/** ``status in (Delivered, Returned)`` */
export function filterText(f: MetricFilter): string {
  const op = OP_TEXT[f.op] ?? f.op;
  if (f.values.length === 0) return `${f.dimension} ${op}`;
  const values = f.values.map((v) => String(v));
  if (f.op === "between")
    return `${f.dimension} between ${values[0]} and ${values[1]}`;
  return `${f.dimension} ${op} ${values.length > 1 ? `(${values.join(", ")})` : values[0]}`;
}

/** ``sum(total_amount)``, ``count(*)``, ``count distinct(customer_id)`` */
export function aggregationText(
  m: Pick<Metric, "aggregation" | "column">,
): string {
  const fn = m.aggregation.replace("_", " ");
  return `${fn}(${m.column ?? "*"})`;
}

/** What a refused save says: validation issues, FastAPI's field errors, or the message. */
export function saveProblems(
  error: unknown,
): { message: string; issues: Issue[] } | null {
  if (!error) return null;
  if (error instanceof ApiError) {
    const body = error.body as { detail?: unknown; issues?: Issue[] } | null;
    const issues = Array.isArray(body?.issues) ? body.issues : [];
    if (Array.isArray(body?.detail)) {
      const fields = (body.detail as { loc?: unknown[]; msg?: string }[]).map(
        (d) =>
          `${(d.loc ?? []).filter((p) => p !== "body").join(".")}: ${d.msg ?? "invalid"}`,
      );
      return {
        message: `The definition is not valid: ${fields.join("; ")}`,
        issues,
      };
    }
    return { message: error.detail ?? error.message, issues };
  }
  return {
    message: error instanceof Error ? error.message : String(error),
    issues: [],
  };
}

// ---------------------------------------------------------------- metric drafts (P2.6)

export type DraftStatus = "open" | "accepted" | "dismissed";

/** A metric drafted from a source's query log (harness.semantic.MetricDraft). */
export interface MetricDraft {
  id: string;
  entity: string;
  metric: Metric;
  computes: string;
  statements: number;
  users: number;
  last_seen: string;
  aliases: string[];
  example: string;
  source: string;
  skill: string;
  drafted_at: string;
  status: DraftStatus;
  decided_by: string | null;
  decided_at: string | null;
  note: string;
  accepted_as: string | null;
}

/** What one drafting run did (harness.semantic.DraftRun). */
export interface DraftRun {
  source: string;
  statements: number;
  unparsed: number;
  known: number;
  unmapped: number;
  candidates: number;
  drafted: string[];
  refreshed: number;
  left_out: Record<string, string>;
  deferred: number;
  skipped: string | null;
}

export const DRAFTS_KEY = ["semantic", "drafts"] as const;

export function draftRunSummary(run: DraftRun): string {
  if (run.skipped) return `Nothing read from ${run.source}: ${run.skipped}.`;
  const parts = [
    `Read ${run.statements} logged statements from ${run.source}`,
    `${run.drafted.length} new draft${run.drafted.length === 1 ? "" : "s"}`,
  ];
  if (run.refreshed) parts.push(`${run.refreshed} updated`);
  const left = Object.keys(run.left_out).length;
  if (left) parts.push(`${left} left out`);
  if (run.deferred) parts.push(`${run.deferred} waiting for the next run`);
  return `${parts.join(", ")}.`;
}
