/** Shapes of the evals API (app/routers/evals.py, harness/evals/history.py). */

export type RunKind = "golden" | "agents";

export interface RunListing {
  id: string;
  kind: RunKind;
  set_name: string;
  mode: string;
  started_at: string;
  finished_at: string;
  correct: number;
  total: number;
  skipped: number;
  cost: string;
  tokens_per_answer: number | null;
  sampled: boolean;
  previous: string | null;
  regressed: number;
  fixed: number;
}

export interface CaseRow {
  id: string;
  question: string;
  tags: string[];
  expected: string;
  outcome: string | null;
  lane: string | null;
  correct: boolean;
  skipped: boolean;
  reason: string;
  tokens: number;
  cost: string;
  latency_ms: number;
}

export interface CaseChange {
  id: string;
  question: string;
  change: "regressed" | "fixed";
  reason: string;
}

export interface SkillScoreView {
  skill: string;
  version: string;
  purpose: string;
  cases: number;
  correct: number;
}

export interface RunDetail {
  run: RunListing;
  summary: Record<string, unknown>;
  cases: CaseRow[];
  changes: CaseChange[];
  skills: SkillScoreView[];
}

export const EVALS_KEY = ["evals"] as const;

export function rate(correct: number, total: number): number | null {
  return total ? correct / total : null;
}
