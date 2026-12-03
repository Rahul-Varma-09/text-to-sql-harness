/** Shapes of the review queue API (app/routers/review.py, harness.knowledge.review). */

import type { ArtifactStatus } from "../catalog/api";

export type Decision = "approve" | "reject";

export interface EvidenceItem {
  kind: string;
  score: number;
  details: Record<string, unknown>;
  observed_at: string;
  run_id: string | null;
}

export interface FieldChange {
  field: string;
  before: unknown;
  after: unknown;
}

/** What changed since a person last decided the artifact (a re-review). */
export interface ReviewDiff {
  since_version: number;
  since_status: ArtifactStatus;
  decided_by: string;
  decided_at: string;
  changes: FieldChange[];
  evidence_added: string[];
  evidence_removed: string[];
}

export interface ReviewItem {
  artifact_id: string;
  source_id: string;
  kind: string;
  subject: string;
  payload: Record<string, unknown>;
  status: ArtifactStatus;
  confidence: number | null;
  impact: number | null;
  priority: number;
  version: number;
  updated_at: string;
  updated_by: string;
  reason: string;
  evidence: EvidenceItem[];
  diff: ReviewDiff | null;
}

export interface ReviewPage {
  total: number;
  items: ReviewItem[];
}

export interface DecisionResult {
  artifact_id: string;
  outcome: "decided" | "unchanged" | "conflict" | "not_found";
  status: ArtifactStatus | null;
  version: number | null;
}

export const REVIEW_KEY = ["review"] as const;

/** Artifact kinds ingestion proposes, as the queue's kind filter offers them. */
export const KIND_LABEL: Record<string, string> = {
  relationship: "Join",
  column_group: "Column group",
  description: "Description",
  numeric_text: "Number stored as text",
};

export const kindLabel = (kind: string) => KIND_LABEL[kind] ?? kind.replaceAll("_", " ");

const text = (value: unknown) => (typeof value === "string" ? value : "");

function endpoint(value: unknown): string {
  if (typeof value !== "object" || value === null) return "?";
  const side = value as Record<string, unknown>;
  return `${text(side.object)}.${text(side.column)}`;
}

/** What the artifact proposes, in one line: the join, the group, or the description. */
export function proposal(item: Pick<ReviewItem, "kind" | "payload">): string {
  const p = item.payload;
  switch (item.kind) {
    case "relationship":
      return text(p.join) || `${endpoint(p.from)} = ${endpoint(p.to)}`;
    case "column_group":
      return `${text(p.object)}.${text(p.column)} is ${text(p.group).replaceAll("_", " ")}`;
    case "description":
      return text(p.text);
    case "numeric_text":
      return `${text(p.object)}.${text(p.column)} holds numbers as ${text(p.native_type)}`;
    default:
      return JSON.stringify(p);
  }
}

/** A JSON value for a diff cell or a payload field. */
export function show(value: unknown): string {
  if (value === null || value === undefined) return "—";
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}

/** An evidence item's explanation (``details.detail``), or its other details. */
export function evidenceDetail(item: EvidenceItem): string {
  const { detail, ...rest } = item.details;
  if (typeof detail === "string") return detail;
  return Object.keys(rest).length > 0 ? JSON.stringify(rest) : "";
}
