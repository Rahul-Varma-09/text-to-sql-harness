/** Shapes of the insights API (app/routers/insights.py, harness.insights). */

export type Category = "mistake" | "growth";
export type Kind = "invariant_violation" | "anomaly" | "change_explanation" | "growth_opportunity";
export type Decision = "approve" | "hold" | "reject";
export type FindingStatus = "new" | "accepted" | "dismissed";
export type CheckStatus = "verified" | "mismatch" | "unverifiable" | "failed";

export interface Impact {
  amount: number;
  currency: string;
  basis: string;
}

export interface FindingSummary {
  id: string;
  kind: Kind;
  category: Category;
  domain: string;
  title: string;
  summary: string;
  segment: Record<string, unknown>;
  impact: Impact | null;
  confidence: number;
  verdict: Decision | null;
  validation: CheckStatus | null;
  status: FindingStatus;
  detected_at: string;
  first_seen_at: string | null;
  times_seen: number;
}

export interface FindingPage {
  total: number;
  items: FindingSummary[];
}

export interface Measure {
  kind: "value" | "ratio" | "per_sample" | "pairs" | "share_trend";
  metric: string;
  per: string | null;
  dimension: string | null;
  basket: string | null;
  items: unknown[];
}

export interface Evidence {
  ir: {
    metrics: string[];
    dimensions: string[];
    filters: { member: string; op: string; values: unknown[] }[];
    time: { dimension: string; period: Record<string, unknown>; granularity: string | null } | null;
  };
  measure: Measure | null;
  observed: number;
  expected: number | null;
  sample_size: number;
  as_of: string;
  result_hash: string;
}

export interface Verdict {
  decision: Decision;
  rule_ids: string[];
  reasons: string[];
  decided_at: string;
  version: string;
}

export interface Validation {
  status: CheckStatus;
  checks: { index: number; status: CheckStatus; observed: number; recomputed: number | null; message: string }[];
  checked_at: string;
  tolerance: number;
}

export interface Disposition {
  status: FindingStatus;
  by: string;
  at: string;
  note: string;
}

export interface FindingDetail extends FindingSummary {
  metrics: string[];
  detector: string;
  detector_version: string;
  key: string;
  evidence: Evidence[];
  verdict_detail: Verdict | null;
  validation_detail: Validation | null;
  disposition: Disposition | null;
  can_decide: boolean;
  can_send: boolean;
}

export interface Narration {
  finding_id: string;
  headline: string;
  what_happened: string;
  why_it_matters: string;
  next_step: string;
  fallback: boolean;
}

export interface DigestItem {
  finding_id: string;
  kind: Kind;
  category: Category;
  domain: string;
  narration: Narration;
  impact: number | null;
  confidence: number;
  verdict: Decision | null;
  validation: CheckStatus | null;
}

export interface DigestView {
  title: string;
  domain: string | null;
  created_at: string;
  items: DigestItem[];
  money_at_stake: number;
  currency: string;
  markdown: string;
}

/** What a governed call did: a delivery is almost always held for approval. */
export interface CallView {
  decision: "allowed" | "denied" | "held" | "failed";
  reason: string;
  message: string;
  approval_id: string | null;
}

export interface Thresholds {
  min_sample: number;
  max_freshness_h: number;
  min_confidence: number;
}

export interface DomainThresholds {
  domain: string;
  thresholds: Thresholds;
  overridden: (keyof Thresholds)[];
  can_edit: boolean;
}

export interface LayaRule {
  id: string;
  verdict: Decision;
  reason: string;
  when: Record<string, unknown>;
}

export interface ThresholdsView {
  defaults: Thresholds;
  domains: DomainThresholds[];
  rules_version: string;
  rules: LayaRule[];
}

export const FINDINGS_KEY = ["insights", "findings"] as const;
export const THRESHOLDS_KEY = ["insights", "thresholds"] as const;

export const KIND_LABEL: Record<Kind, string> = {
  invariant_violation: "Rule broken",
  anomaly: "Anomaly",
  change_explanation: "Change explained",
  growth_opportunity: "Growth opportunity",
};

export const THRESHOLD_LABEL: Record<keyof Thresholds, string> = {
  min_sample: "Minimum sample",
  max_freshness_h: "Maximum age (hours)",
  min_confidence: "Minimum confidence",
};

/** Roles that may ask for a digest or a ticket (each still approved by a person). */
export const SENDERS = ["analyst", "domain_head", "admin"] as const;

export function money(amount: number | null | undefined, currency: string, locale: string): string {
  if (amount === null || amount === undefined) return "—";
  return new Intl.NumberFormat(locale, { style: "currency", currency, maximumFractionDigits: 0 }).format(amount);
}
