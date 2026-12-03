import { http, HttpResponse } from "msw";

import { createApiClient } from "../api";
import type { RuntimeConfig } from "../config";
import type { Answer, AskEvent, ChartSpec } from "../features/chat/types";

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

export class FakeAskBackend {
  readonly requests: Record<string, unknown>[] = [];
  aborted = 0;
  private scripts: Script[] = [];

  constructor(private readonly config: RuntimeConfig) {}

  /** Queue how the next requests are answered, in order. */
  next(...scripts: Script[]): this {
    this.scripts.push(...scripts);
    return this;
  }

  handlers() {
    const url = createApiClient(this.config).url("ask");
    return [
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
