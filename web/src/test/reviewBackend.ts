import { http, HttpResponse, type HttpHandler } from "msw";

import { createApiClient } from "../api";
import type { RuntimeConfig } from "../config";
import type { Decision, DecisionResult, ReviewItem } from "../features/review/api";

const T0 = "2026-12-01T02:00:00Z";

export function reviewItem(id: string, extra: Partial<ReviewItem> = {}): ReviewItem {
  return {
    artifact_id: id,
    source_id: "dw_ch",
    kind: "column_group",
    subject: `silver.sz_trip.${id}`,
    payload: { object: "silver.sz_trip", column: id, group: "status" },
    status: "review",
    confidence: 0.5,
    impact: 2,
    priority: 1,
    version: 1,
    updated_at: T0,
    updated_by: "rules:column_groups",
    reason: "tier: low confidence",
    evidence: [],
    diff: null,
    ...extra,
  };
}

/** A slice of the seed's queue: a high-impact join, a re-reviewed group, a description. */
export function queueFixture(): ReviewItem[] {
  return [
    reviewItem("a-join", {
      kind: "relationship",
      subject: "silver.sz_employee.enterprise_fc_code->silver.sz_fc_master.fc_code",
      payload: {
        from: { object: "silver.sz_employee", column: "enterprise_fc_code" },
        to: { object: "silver.sz_fc_master", column: "fc_code" },
        cardinality: "many_to_one",
        join: "silver.sz_employee.enterprise_fc_code = silver.sz_fc_master.fc_code",
      },
      confidence: 0.8,
      impact: 115,
      priority: 23,
      version: 3,
      updated_by: "rules:relationships",
      reason: "tier: impact 115 >= 50",
      evidence: [
        {
          kind: "name_match",
          score: 0.6,
          details: { detail: "enterprise_fc_code ends with sz_fc_master's key fc_code" },
          observed_at: T0,
          run_id: "run-1",
        },
        {
          kind: "value_overlap",
          score: 1,
          details: { detail: "24 of 24 sampled distinct values are in the parent" },
          observed_at: T0,
          run_id: "run-1",
        },
      ],
    }),
    reviewItem("b-group", {
      subject: "silver.sz_trip.trip_status",
      payload: { object: "silver.sz_trip", column: "trip_status", group: "status" },
      confidence: 0.55,
      impact: 4,
      priority: 1.8,
      version: 4,
      reason: "re-review: changed since approved in v2",
      evidence: [{ kind: "status_type", score: 0.3, details: {}, observed_at: T0, run_id: null }],
      diff: {
        since_version: 2,
        since_status: "approved",
        decided_by: "user:u-9",
        decided_at: T0,
        changes: [
          { field: "group", before: "id", after: "status" },
          { field: "confidence", before: 0.7, after: 0.55 },
        ],
        evidence_added: ["status_type"],
        evidence_removed: ["id_name"],
      },
    }),
    reviewItem("c-desc", {
      kind: "description",
      subject: "silver.sz_trip.close_km",
      payload: {
        object: "silver.sz_trip",
        column: "close_km",
        text: "Odometer reading when the trip closed.",
        input_hash: "h1",
      },
      confidence: 0.7,
      impact: 1,
      priority: 0.3,
      updated_by: "llm:enrichment",
    }),
  ];
}

/**
 * An in-memory stand-in for the review API (app/routers/review.py), served through MSW at the
 * URLs the route config gives. Decisions check the version the reviewer saw, like the server.
 */
export class FakeReviewBackend {
  items: ReviewItem[] = queueFixture();
  readonly decisions: { decision: Decision; note: string; items: { artifact_id: string; version: number }[] }[] = [];
  readonly pageRequests: URLSearchParams[] = [];

  constructor(private readonly config: RuntimeConfig) {}

  /** Someone else changed an artifact: its version moves on. */
  bump(id: string) {
    this.items = this.items.map((i) => (i.artifact_id === id ? { ...i, version: i.version + 1 } : i));
  }

  handlers(): HttpHandler[] {
    const api = createApiClient(this.config);
    const at = (path?: string) => `*${api.url("review", path)}`;
    return [
      http.get(at(), ({ request }) => {
        const query = new URL(request.url).searchParams;
        this.pageRequests.push(query);
        const source = query.get("source_id");
        const kind = query.get("kind");
        const limit = Number(query.get("limit") ?? "50");
        const offset = Number(query.get("offset") ?? "0");
        const matching = this.items
          .filter((i) => i.status === "review")
          .filter((i) => (!source || i.source_id === source) && (!kind || i.kind === kind))
          .sort((a, b) => b.priority - a.priority);
        return HttpResponse.json({ total: matching.length, items: matching.slice(offset, offset + limit) });
      }),
      http.post(at("decisions"), async ({ request }) => {
        const body = (await request.json()) as FakeReviewBackend["decisions"][number];
        this.decisions.push(body);
        const status = body.decision === "approve" ? "approved" : "rejected";
        const results: DecisionResult[] = body.items.map(({ artifact_id, version }) => {
          const found = this.items.find((i) => i.artifact_id === artifact_id);
          if (!found) return { artifact_id, outcome: "not_found", status: null, version: null };
          if (found.version !== version) {
            return { artifact_id, outcome: "conflict", status: found.status, version: found.version };
          }
          const decided = { ...found, status, version: found.version + 1, diff: null } as ReviewItem;
          this.items = this.items.map((i) => (i.artifact_id === artifact_id ? decided : i));
          return { artifact_id, outcome: "decided", status, version: decided.version };
        });
        return HttpResponse.json(results);
      }),
      http.get(at(":artifactId"), ({ params }) => {
        const found = this.items.find((i) => i.artifact_id === params.artifactId);
        return found
          ? HttpResponse.json(found)
          : HttpResponse.json({ detail: `no artifact '${String(params.artifactId)}'` }, { status: 404 });
      }),
    ];
  }
}
