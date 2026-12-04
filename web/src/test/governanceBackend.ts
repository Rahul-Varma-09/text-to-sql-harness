import { http, HttpResponse, type HttpHandler } from "msw";

import { createApiClient } from "../api";
import type { RuntimeConfig } from "../config";
import type { AuditEntry, BoardTask, KillSwitch, PolicyView, TokenView } from "../features/admin/api";
import type { ApprovalView, Verdict } from "../features/approvals/api";

const T0 = "2026-12-04T09:00:00Z";
const LATER = "2026-12-05T09:00:00Z";

export function approval(id: string, extra: Partial<ApprovalView> = {}): ApprovalView {
  return {
    approval_id: id,
    tool: "notify.send",
    tool_version: "1.0.0",
    arguments: { channel: "ops", text: "Revenue fell 12% in week 47" },
    requested_by: "agent:analyst",
    on_behalf_of: "u-asha",
    requested_at: T0,
    expires_at: LATER,
    status: "pending",
    verdict: null,
    decided_by: null,
    decided_at: null,
    note: "",
    outcome: null,
    can_decide: true,
    can_cancel: false,
    ...extra,
  };
}

export const LAYA_REVIEW: Verdict = {
  reviewer: "laya",
  outcome: "review",
  summary: "A message to a shared channel.",
  reasons: ["external side effect", "sample under 30 rows"],
  rules: ["external-message", "min-sample"],
  version: "v1@abc123",
  at: T0,
};

export function token(id: string, extra: Partial<TokenView> = {}): TokenView {
  return {
    token_id: id,
    principal: "user:u-asha",
    scopes: ["query.*"],
    budget_units: 20,
    depth: 0,
    lineage: [],
    issued_by: "user:u-asha",
    issued_at: T0,
    expires_at: LATER,
    state: "active",
    ...extra,
  };
}

export const POLICY: PolicyView = {
  version: "v1@883822ce6cff",
  file: "governance/policies/tools.yaml",
  default: "deny",
  document: {
    version: 1,
    rules: [
      { id: "ask-questions", effect: "allow", tools: ["query.*"], roles: null, kinds: null, arguments: {}, reason: "" },
      {
        id: "agents-search-narrowly",
        effect: "deny",
        tools: ["semantic.search"],
        roles: null,
        kinds: ["agent"],
        arguments: { top_k: { min: 21 } },
        reason: "An agent may fetch at most 20 search hits per call.",
      },
    ],
    clear: [
      {
        id: "data-people-see-column-values",
        tools: ["catalog.describe_object"],
        fields: ["columns[].top_values"],
        roles: ["data_engineer", "data_steward", "admin"],
        kinds: ["user"],
      },
    ],
  },
};

export function boardTask(id: string, extra: Partial<BoardTask> = {}): BoardTask {
  return {
    task_id: id,
    kind: "agent.analyst",
    runs_as: "agent:analyst",
    runs_as_id: "analyst",
    on_behalf_of: "u-asha",
    parent_task_id: null,
    depth: 0,
    status: "running",
    submitted_at: T0,
    started_at: T0,
    finished_at: null,
    max_steps: 8,
    steps: [{ at: T0, tool: "query.ask", decision: "allowed", reason: "ok" }],
    notes: [{ at: T0, kind: "plan", text: "1. find the week revenue fell", data: {} }],
    summary: "",
    error: null,
    cancelled_by: null,
    last_seq: 3,
    ...extra,
  };
}

/** A stream the test feeds: ``send`` pushes SSE frames to the open monitor. */
export class TaskStream {
  private controller: ReadableStreamDefaultController<Uint8Array> | null = null;
  private readonly encoder = new TextEncoder();
  opened = 0;

  body(snapshot: BoardTask[]): ReadableStream<Uint8Array> {
    this.opened += 1;
    return new ReadableStream<Uint8Array>({
      start: (controller) => {
        this.controller = controller;
        controller.enqueue(this.encoder.encode(`event: snapshot\ndata: ${JSON.stringify(snapshot)}\n\n`));
      },
    });
  }

  send(task: BoardTask) {
    this.controller?.enqueue(this.encoder.encode(`event: task\ndata: ${JSON.stringify(task)}\n\n`));
  }

  drop() {
    this.controller?.close();
    this.controller = null;
  }
}

/**
 * In-memory stand-ins for the approvals and admin APIs (app/routers/approvals.py and
 * admin.py), served through MSW at the configured URLs.
 */
export class FakeGovernanceBackend {
  approvals: ApprovalView[] = [];
  decisions: { id: string; verb: string; body: Record<string, string> }[] = [];
  /** How an approved call comes out (the gateway runs it). */
  runOutcome: { status: "executed" | "failed"; message: string } = { status: "executed", message: "" };
  tokens: TokenView[] = [];
  killSwitch: KillSwitch = { engaged: false, cutoff: null };
  killReasons: string[] = [];
  audit: AuditEntry[] = [];
  auditRequests: URLSearchParams[] = [];
  tasks: BoardTask[] = [];
  readonly stream = new TaskStream();

  constructor(private readonly config: RuntimeConfig) {}

  handlers(): HttpHandler[] {
    const api = createApiClient(this.config);
    const approvals = (path?: string) => `*${api.url("approvals", path)}`;
    const admin = (path: string) => `*${api.url("admin", path)}`;
    return [
      http.get(approvals(), () => HttpResponse.json(this.approvals.filter((a) => a.status === "pending" && a.can_decide))),
      http.post(approvals(":id/:verb"), async ({ params, request }) => {
        const id = String(params.id);
        const verb = String(params.verb);
        const body = (await request.json()) as Record<string, string>;
        const found = this.approvals.find((a) => a.approval_id === id);
        if (!found) return HttpResponse.json({ detail: `no approval '${id}'` }, { status: 404 });
        if (found.status !== "pending") {
          return HttpResponse.json({ detail: `approval '${id}' is already ${found.status}` }, { status: 409 });
        }
        this.decisions.push({ id, verb, body });
        const status = verb === "approve" ? this.runOutcome.status : verb === "reject" ? "rejected" : "cancelled";
        const decided: ApprovalView = { ...found, status, decided_by: "user:u-ravi", note: body.note ?? body.reason ?? "" };
        this.approvals = this.approvals.map((a) => (a.approval_id === id ? decided : a));
        return HttpResponse.json({ approval: decided, message: verb === "approve" ? this.runOutcome.message : "" });
      }),
      http.get(admin("policy"), () => HttpResponse.json(POLICY)),
      http.get(admin("tokens"), () => HttpResponse.json({ tokens: this.tokens, kill_switch: this.killSwitch })),
      http.post(admin("tokens/:id/revoke"), ({ params }) => {
        const id = String(params.id);
        this.tokens = this.tokens.map((t) =>
          t.token_id === id || t.lineage.includes(id) ? { ...t, state: "revoked" } : t,
        );
        return new HttpResponse(null, { status: 204 });
      }),
      http.post(admin("kill-switch"), async ({ request }) => {
        const { reason } = (await request.json()) as { reason: string };
        this.killReasons.push(reason);
        this.killSwitch = { engaged: true, cutoff: "2026-12-04T10:00:00Z" };
        this.tokens = this.tokens.map((t) => (t.state === "active" ? { ...t, state: "killed" } : t));
        return HttpResponse.json(this.killSwitch);
      }),
      http.get(admin("audit"), ({ request }) => {
        const query = new URL(request.url).searchParams;
        this.auditRequests.push(query);
        const action = query.get("action");
        const subject = query.get("subject");
        return HttpResponse.json(
          this.audit.filter((e) => (!action || e.action.startsWith(action)) && (!subject || e.subject === subject)),
        );
      }),
      http.post(admin("tasks/stream"), () =>
        new HttpResponse(this.stream.body(this.tasks), { headers: { "Content-Type": "text/event-stream" } }),
      ),
    ];
  }
}
