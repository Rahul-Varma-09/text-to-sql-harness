/** Shapes of the catalog read API (harness.knowledge.browse). */

export type ArtifactStatus =
  | "proposed"
  | "auto_accepted"
  | "provisional"
  | "review"
  | "hidden"
  | "approved"
  | "rejected";

export type ObjectKind = "table" | "view" | "materialized_view" | "collection";

export interface ObjectSummary {
  object_id: string;
  namespace: string;
  name: string;
  kind: ObjectKind;
  columns: number;
  grouped_columns: number;
  described_columns: number;
  estimated_rows: number | null;
  description: string | null;
  removed: boolean;
  last_seen_run: string;
}

interface ArtifactBrief {
  status: ArtifactStatus;
  confidence: number | null;
  updated_by: string;
  version: number;
}

export interface ColumnProfile {
  column: string;
  null_fraction: number;
  distinct_estimate: number;
  min_value: unknown;
  max_value: unknown;
  top_values: [unknown, number][];
  sampled_rows: number;
}

export interface ColumnView {
  name: string;
  native_type: string;
  nullable: boolean;
  comment: string;
  in_primary_key: boolean;
  in_sort_key: boolean;
  profile: ColumnProfile | null;
  group: (ArtifactBrief & { group: string }) | null;
  description: (ArtifactBrief & { text: string }) | null;
  /** Its text values are all numbers and no reviewer has said that is intended. */
  numbers_as_text: boolean;
}

export interface RelationshipView {
  subject: string;
  from_object: string;
  from_column: string;
  to_object: string;
  to_column: string;
  cardinality: string;
  join: string;
  status: ArtifactStatus;
  confidence: number | null;
  evidence: { kind: string; score: number; detail: string }[];
}

export interface ObjectDetail extends ObjectSummary {
  comment: string;
  primary_key: string[];
  sort_key: string[];
  partition_key: string[];
  profiled_at: string | null;
  first_seen_run: string;
  column_views: ColumnView[];
  outgoing: RelationshipView[];
  incoming: RelationshipView[];
}

/** ``namespace.name`` of an object, as relationship payloads name them. */
export const qualified = (o: { namespace: string; name: string }) => `${o.namespace}.${o.name}`;
