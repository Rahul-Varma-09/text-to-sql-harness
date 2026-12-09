/**
 * The ask stream's events (harness/query/ask.py), as the API sends them: one per
 * server-sent event, `event: <type>` and `data: <json>`. Field names match the API's.
 */
import type { AgentStepEvent } from "../agents/api";
import type { ForecastBlockData } from "../forecasts/api";

export type Stage =
  | "route"
  | "retrieve"
  | "query"
  | "plan"
  | "compile"
  | "validate"
  | "execute"
  | "compose"
  | "investigate";

export type Route = "L0" | "L1" | "L2" | "L3" | "clarify" | "out_of_scope" | "refused";

export type Outcome =
  | "answered"
  | "clarify"
  | "out_of_scope"
  | "refused"
  | "not_available"
  | "cannot_answer"
  | "failed";

export type Scalar = string | number | boolean | null;

export interface QueryIR {
  readonly version: number;
  readonly metrics: readonly string[];
  readonly dimensions: readonly string[];
  readonly filters: readonly { member: string; op: string; values: readonly Scalar[] }[];
  readonly time: {
    readonly dimension: string;
    readonly period: Record<string, unknown>;
    readonly granularity: string | null;
  } | null;
  readonly order_by: readonly { member: string; direction: "asc" | "desc" }[];
  readonly limit: number | null;
}

export interface ResultColumn {
  readonly name: string;
  readonly native_type: string;
}

export type Granularity = "day" | "week" | "month" | "quarter" | "year";

/** How to show one result column (ask.py `ResultField`). */
export interface ResultField {
  readonly name: string;
  readonly label: string;
  readonly role: "dimension" | "time" | "metric";
  readonly format: "number" | "currency" | "percent";
  readonly granularity: Granularity | null;
}

/** The statement behind the rows, for the "show query" panel (ask.py `ShownQuery`). */
export interface ShownQuery {
  readonly source_id: string;
  readonly dialect: string;
  readonly statement: string;
}

export interface ChartSpec {
  readonly type: "kpi" | "line" | "bar" | "table";
  readonly x: string | null;
  readonly y: readonly string[];
  readonly series: string | null;
  readonly stacked: boolean;
  readonly horizontal: boolean;
  readonly reason: string;
}

export interface AnswerSection {
  readonly title: string;
  /** Markdown: paragraphs, `- ` bullets, **bold**, `code`. */
  readonly body: string;
}

export interface Answer {
  readonly headline: string;
  readonly sections: readonly AnswerSection[];
  readonly follow_ups: readonly string[];
  readonly caveats: readonly string[];
  readonly chart: ChartSpec;
  readonly fallback: boolean;
  readonly rejected: readonly string[];
  readonly attempts: number;
  readonly model: string | null;
  readonly skill: string;
}

export interface SessionEvent {
  readonly type: "session";
  readonly session_id: string;
  readonly turn: number;
  readonly resumed: boolean;
}
export interface StatusEvent {
  readonly type: "status";
  readonly stage: Stage;
  readonly message: string;
}
export interface LaneEvent {
  readonly type: "lane";
  readonly route: Route;
  readonly reason: string;
  readonly clarification: string;
}
export interface QueryEvent {
  readonly type: "query";
  readonly ir: QueryIR;
  readonly via: "generated" | "merged";
  readonly changes: readonly string[];
}
export interface CacheEvent {
  readonly type: "cache";
  readonly kind: "semantic" | "result";
  readonly fetched_at: string;
  readonly age_s: number;
}
export interface ResultEvent {
  readonly type: "result";
  readonly columns: readonly ResultColumn[];
  readonly rows: readonly (readonly Scalar[])[];
  readonly truncated: boolean;
  readonly chart: ChartSpec;
  readonly fields: readonly ResultField[];
  readonly query: ShownQuery | null;
}
export interface AnswerEvent {
  readonly type: "answer";
  readonly answer: Answer;
}
/** How an L3 investigation went (P9.4): the Analyst's task, steps, tools and why it stopped. */
export interface InvestigationEvent {
  readonly type: "investigation";
  readonly task_id: string;
  readonly steps: number;
  readonly partial: boolean;
  readonly stopped: string | null;
  readonly tools: readonly string[];
  /** The agent's token use, its delegations' included (P9.8). */
  readonly input_tokens?: number;
  readonly output_tokens?: number;
  /** Tools whose call was refused or failed, one entry per call (P9.8). */
  readonly failed_tools?: readonly string[];
}
/** The published forecast of the series the answer shows over time (P8.8). */
export interface ForecastEvent {
  readonly type: "forecast";
  readonly forecast: ForecastBlockData;
}
export interface ErrorEvent {
  readonly type: "error";
  readonly stage: Stage;
  readonly code: string;
  readonly message: string;
}
export interface DoneEvent {
  readonly type: "done";
  readonly outcome: Outcome;
  readonly session_id: string;
  readonly turn: number;
  readonly elapsed_ms: number;
  readonly message: string;
}

export type AskEvent =
  | SessionEvent
  | StatusEvent
  | LaneEvent
  | QueryEvent
  | CacheEvent
  | ResultEvent
  | AnswerEvent
  | InvestigationEvent
  | AgentStepEvent
  | ForecastEvent
  | ErrorEvent
  | DoneEvent;

export const EVENT_TYPES: ReadonlySet<AskEvent["type"]> = new Set([
  "session",
  "status",
  "lane",
  "query",
  "cache",
  "result",
  "answer",
  "investigation",
  "agent_step",
  "forecast",
  "error",
  "done",
]);

/** What the client sends (app/routers/ask.py `AskBody`). */
export interface AskRequest {
  readonly question: string;
  readonly session_id?: string;
  readonly max_age_s?: number;
}

/** One conversation in the history list (GET ROUTE_SESSIONS, harness/memory `ConversationSummary`). */
export interface ConversationSummary {
  readonly session_id: string;
  /** The conversation's first question. */
  readonly title: string;
  readonly started_at: string;
  readonly last_asked_at: string;
  readonly turns: number;
  readonly last_question: string;
  readonly last_headline: string;
}

export type Rating = "up" | "down";

/** A turn as the memory log keeps it (harness/memory `Turn`). */
export interface StoredTurn {
  readonly number: number;
  readonly question: string;
  readonly asked_at: string;
  readonly status: "open" | "answered" | "failed";
  readonly route: string | null;
  readonly route_reason: string;
  readonly ir: QueryIR | null;
  readonly via: "generated" | "merged" | null;
  readonly changes: readonly string[];
  readonly headline: string;
  readonly rows: number | null;
  /** ``stage: reason`` for a failed turn. */
  readonly failure: string;
  /** The owner's latest feedback (P4.4). */
  readonly rating: Rating | null;
  readonly correction: string;
  /** The ask stream's events as they were shown, so the turn reopens the same; empty for a
   * turn kept before transcripts were, or one left mid-way. */
  readonly transcript?: readonly AskEvent[];
}

/** A conversation to resume (GET ROUTE_SESSIONS/{id}, harness/memory `WorkingSet`). */
export interface Conversation {
  readonly session_id: string;
  readonly owner: string | null;
  readonly started_at: string | null;
  readonly turns: readonly StoredTurn[];
}
