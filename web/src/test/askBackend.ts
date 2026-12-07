import { http, HttpResponse } from "msw";

import { createApiClient } from "../api";
import type { RuntimeConfig } from "../config";
import type { TaskTrace } from "../features/agents/api";
import type { Answer, AskEvent, ChartSpec, Conversation, ConversationSummary } from "../features/chat/types";

/** How the next ask request is answered. */
export type Script =
  | { kind: "stream"; events: AskEvent[] }
  /** Sends ``events`` then keeps the stream open until the client aborts. */
  | { kind: "hang"; events: AskEvent[] }
  /** Sends ``events`` then closes without ``done`` (a dropped connection). */
  | { kind: "drop"; events: AskEvent[] }
  | { kind: "http"; status: number; detail: string };

export const frame = (event: AskEvent) => `event: ${event.type}\ndata: ${JSON.stringify(event)}\n\n`;

export const SQL = 'SELECT "customers".city, sum("orders".total_amount) FROM orders GROUP BY 1';

const CHART: ChartSpec = { type: "bar", x: "customers.city", y: ["orders.revenue"], series: null, stacked: false, horizontal: false, reason: "a comparison" };

export function answer(headline: string, overrides: Partial<Answer> = {}): Answer {
  return {
    headline,
    sections: [
      { title: "Key findings", body: "- **Pune** leads with ₹6,00,000.\n- Mumbai follows." },
      { title: "How this was calculated", body: "- **Revenue** (`orders.revenue`): sum of `total_amount`." },
    ],
    follow_ups: [],
    caveats: [],
    chart: CHART,
    fallback: false,
    rejected: [],
    attempts: 1,
    model: "small-model",
    skill: "answer-composition@1.0.0",
    ...overrides,
  };
}

/** The events of a full answer in session ``sessionId``, turn ``turn``. */
export function answered(sessionId: string, turn: number, headline = "Pune leads revenue."): AskEvent[] {
  return [
    { type: "session", session_id: sessionId, turn, resumed: turn > 1 },
    { type: "status", stage: "route", message: "Reading the question" },
    { type: "lane", route: "L1", reason: "a new question", clarification: "" },
    { type: "status", stage: "query", message: "Working out the query" },
    {
      type: "query",
      via: "generated",
      changes: [],
      ir: { version: 1, metrics: ["orders.revenue"], dimensions: ["customers.city"], filters: [], time: null, order_by: [], limit: null },
    },
    { type: "status", stage: "compose", message: "Writing the answer" },
    {
      type: "result",
      columns: [
        { name: "customers.city", native_type: "string" },
        { name: "orders.revenue", native_type: "number" },
      ],
      rows: [["Pune", 600000], ["Mumbai", 300000]],
      truncated: false,
      chart: CHART,
      fields: [
        { name: "customers.city", label: "Customer city", role: "dimension", format: "number", granularity: null },
        { name: "orders.revenue", label: "Revenue", role: "metric", format: "currency", granularity: null },
      ],
      query: { source_id: "dw_ch", dialect: "clickhouse", statement: SQL },
    },
    { type: "answer", answer: answer(headline) },
    { type: "done", outcome: "answered", session_id: sessionId, turn, elapsed_ms: 1234, message: "" },
  ];
}

/** A stored conversation with ``n`` answered turns, as GET ROUTE_SESSIONS/{id} returns it. */
export function conversation(sessionId: string, questions: string[], status: "answered" | "failed" = "answered"): Conversation {
  return {
    session_id: sessionId,
    owner: "u-asha",
    started_at: "2026-12-03T09:00:00Z",
    turns: questions.map((question, i) => ({
      number: i + 1,
      question,
      asked_at: `2026-12-03T09:0${i}:00Z`,
      status: i === questions.length - 1 ? status : "answered",
      route: "L1",
      route_reason: "a new question",
      ir: { version: 1, metrics: ["orders.revenue"], dimensions: ["customers.city"], filters: [], time: null, order_by: [], limit: null },
      via: i === 0 ? "generated" : "merged",
      changes: [],
      headline: status === "failed" && i === questions.length - 1 ? "" : `Answer to ${question}`,
      rows: 2,
      failure: "",
      rating: null,
      correction: "",
    })),
  };
}

export function summary(c: Conversation): ConversationSummary {
  const last = c.turns.at(-1);
  return {
    session_id: c.session_id,
    title: c.turns[0]?.question ?? "",
    started_at: c.started_at ?? "",
    last_asked_at: last?.asked_at ?? "",
    turns: c.turns.length,
    last_question: last?.question ?? "",
    last_headline: last?.headline ?? "",
  };
}

export class FakeAskBackend {
  readonly requests: Record<string, unknown>[] = [];
  /** Conversations the sessions endpoints serve, newest first; tests add to it. */
  readonly conversations: Conversation[] = [];
  historyRequests = 0;
  /** Feedback received, in order: the conversation, the turn number and the body. */
  readonly feedback: { sessionId: string; turn: number; body: unknown }[] = [];
  /** Answer the next feedback with this HTTP error instead of accepting it. */
  feedbackError: { status: number; detail: string } | null = null;
  aborted = 0;
  /** Agent task traces served at ROUTE_ASK/tasks/<id>; a missing one is 404. */
  readonly traces = new Map<string, TaskTrace>();
  private scripts: Script[] = [];

  constructor(private readonly config: RuntimeConfig) {}

  /** Queue how the next requests are answered, in order. */
  next(...scripts: Script[]): this {
    this.scripts.push(...scripts);
    return this;
  }

  handlers() {
    const api = createApiClient(this.config);
    const url = api.url("ask");
    const sessions = api.url("sessions");
    return [
      http.get(`*${sessions}`, () => {
        this.historyRequests += 1;
        return HttpResponse.json(this.conversations.map(summary));
      }),
      http.post(`*${sessions}/:id/turns/:turn/feedback`, async ({ params, request }) => {
        if (this.feedbackError) {
          const { status, detail } = this.feedbackError;
          this.feedbackError = null;
          return HttpResponse.json({ detail }, { status });
        }
        const body = (await request.json()) as { rating: string; correction?: string };
        this.feedback.push({ sessionId: String(params.id), turn: Number(params.turn), body });
        return HttpResponse.json({ number: Number(params.turn), rating: body.rating, correction: body.correction ?? "" });
      }),
      http.get(`*${sessions}/:id`, ({ params }) => {
        const found = this.conversations.find((c) => c.session_id === params.id);
        if (params.id === "someone-elses") return HttpResponse.json({ detail: "this conversation belongs to another user" }, { status: 403 });
        return found ? HttpResponse.json(found) : HttpResponse.json({ detail: "not found" }, { status: 404 });
      }),
      http.get(`*${url}/tasks/:id`, ({ params }) => {
        const trace = this.traces.get(String(params.id));
        return trace ? HttpResponse.json(trace) : HttpResponse.json({ detail: `no task ${String(params.id)} on the board` }, { status: 404 });
      }),
      http.post(`*${url}`, async ({ request }) => {
        this.requests.push((await request.json()) as Record<string, unknown>);
        const script = this.scripts.shift();
        if (!script) return HttpResponse.json({ detail: "no scripted answer" }, { status: 500 });
        if (script.kind === "http") return HttpResponse.json({ detail: script.detail }, { status: script.status });
        const encoder = new TextEncoder();
        const body = new ReadableStream<Uint8Array>({
          start: (controller) => {
            for (const event of script.events) controller.enqueue(encoder.encode(frame(event)));
            if (script.kind === "hang") {
              request.signal.addEventListener("abort", () => {
                this.aborted += 1;
                controller.close();
              });
              return;
            }
            controller.close();
          },
        });
        return new HttpResponse(body, { headers: { "Content-Type": "text/event-stream" } });
      }),
    ];
  }
}
