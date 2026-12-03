/** Shapes of the sources API (harness.knowledge SourceView, ConnectionTest; harness.jobs JobTicket). */

export type RunStatus = "running" | "succeeded" | "failed";

export interface IngestRun {
  run_id: string;
  source_id: string;
  started_at: string;
  finished_at: string | null;
  status: RunStatus;
  schema_hash: string | null;
  stats: Record<string, unknown>;
  error: string | null;
}

export interface SourceView {
  source_id: string;
  configured: boolean;
  adapter: string | null;
  /** Connection properties from settings; the password is never sent. */
  host: string | null;
  /** null = the adapter's default port. */
  port: number | null;
  user: string | null;
  database: string[];
  /** TLS; null when the source is no longer configured. */
  secure: boolean | null;
  db_role: string | null;
  analytics_route: string | null;
  registered: boolean;
  display_name: string | null;
  description: string;
  registered_at: string | null;
  updated_at: string | null;
  last_run: IngestRun | null;
}

export interface ConnectionTest {
  source_id: string;
  ok: boolean;
  detail: string;
  latency_ms: number;
  checked_at: string;
}

export interface RunSummary {
  run: IngestRun;
  new: string[];
  changed: string[];
  unchanged: number;
  removed: string[];
  processed: string[];
}

export interface JobTicket {
  job_id: string;
  state: "queued" | "succeeded";
  run: RunSummary | null;
}

export const SOURCES_KEY = ["sources"] as const;
