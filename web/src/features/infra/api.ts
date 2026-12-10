/** Shapes of the Infra API (GET admin/infra; harness/infra/monitor.py). */

export type ComponentKind =
  "metadata" | "source" | "vectors" | "cache" | "semantic" | "llm" | "jobs";
export type ComponentState = "up" | "down" | "not_configured" | "not_probed";

export interface ComponentStatus {
  key: string;
  name: string;
  kind: ComponentKind;
  state: ComponentState;
  /** host:port only, never credentials. */
  target: string | null;
  detail: string;
  latency_ms: number | null;
  /** The app needs it to answer questions; otherwise a feature degrades. */
  required: boolean;
}

export interface InfraReport {
  checked_at: string;
  timeout_s: number;
  components: ComponentStatus[];
}

export const INFRA_KEY = ["admin", "infra"] as const;
