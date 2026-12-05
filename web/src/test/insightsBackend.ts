import { http, HttpResponse, type HttpHandler } from "msw";

import { createApiClient } from "../api";
import type { RuntimeConfig } from "../config";
import type { CallView, DigestView, FindingDetail, Narration, Thresholds, ThresholdsView } from "../features/insights/api";

const T0 = "2026-12-05T10:00:00Z";

export function finding(id: string, extra: Partial<FindingDetail> = {}): FindingDetail {
  return {
    id,
    kind: "growth_opportunity",
    category: "growth",
    domain: "sales",
    title: "Hyderabad lags its peers on revenue per order",
    summary: "Hyderabad's revenue per order was 9,623 (order count 6), against 28,244 for the top 25% of city peers.",
    segment: { "customers.city": "Hyderabad" },
    impact: { amount: 111723.12, currency: "INR", basis: "Revenue at the top quarter's rate." },
    confidence: 0.84,
    verdict: "hold",
    validation: "verified",
    status: "new",
    detected_at: T0,
    first_seen_at: T0,
    times_seen: 1,
    metrics: ["orders.revenue", "orders.order_count"],
    detector: "growth",
    detector_version: "peer:city-order-value@v1",
    key: "city-order-value|Hyderabad",
    evidence: [
      {
        ir: {
          metrics: ["orders.revenue", "orders.order_count"],
          dimensions: [],
          filters: [{ member: "customers.city", op: "equals", values: ["Hyderabad"] }],
          time: { dimension: "orders.order_date", period: { kind: "absolute", start: "2026-09-06", end: "2026-12-04" }, granularity: null },
        },
        measure: { kind: "ratio", metric: "orders.revenue", per: "orders.order_count", dimension: null, basket: null, items: [] },
        observed: 9623.1,
        expected: 28243.62,
        sample_size: 6,
        as_of: T0,
        result_hash: "sha256:peer",
      },
    ],
    verdict_detail: {
      decision: "hold",
      rule_ids: ["small-sample"],
      reasons: ["Only 6 records behind it; 30 are wanted before acting unseen."],
      decided_at: T0,
      version: "v1@abc",
    },
    validation_detail: {
      status: "verified",
      checks: [{ index: 0, status: "verified", observed: 9623.1, recomputed: 9623.1, message: "" }],
      checked_at: T0,
      tolerance: 0.001,
    },
    disposition: null,
    can_decide: true,
    can_send: true,
    ...extra,
  };
}

export const BILLING = finding("f-billing", {
  kind: "invariant_violation",
  category: "mistake",
  domain: "operations",
  title: "Billed value below booked value (customer city Jaipur)",
  summary: "Jaipur billed 10,497.96 against 13,215.4 booked over 29 shipments.",
  impact: { amount: 2717.44, currency: "INR", basis: "Booked value not billed." },
  verdict: "reject",
  validation: "mismatch",
});

export const DEFAULTS: Thresholds = { min_sample: 30, max_freshness_h: 24, min_confidence: 0.6 };

const NARRATION: Narration = {
  finding_id: "f-peer",
  headline: "Hyderabad earns far less per order than the best cities.",
  what_happened: "Its orders brought in much less each than the top quarter of cities.",
  why_it_matters: "Matching them is worth an estimated amount in revenue.",
  next_step: "Confirm the six orders are complete, then compare pricing.",
  fallback: false,
};

/** In-memory stand-in for the insights API (app/routers/insights.py), served through MSW. */
export class FakeInsightsBackend {
  findings: FindingDetail[] = [finding("f-peer"), BILLING];
  requests: URLSearchParams[] = [];
  decisions: { id: string; verb: string; body: Record<string, unknown> }[] = [];
  sent: Record<string, unknown>[] = [];
  tickets: { id: string; body: Record<string, unknown> }[] = [];
  thresholdChanges: { domain: string; body: Record<string, unknown> | null }[] = [];
  /** Domains the signed-in user heads (``can_edit``). */
  heads: string[] = [];
  overrides: Record<string, Partial<Thresholds>> = {};
  narrated = 0;

  constructor(private readonly config: RuntimeConfig) {}

  thresholds(): ThresholdsView {
    return {
      defaults: DEFAULTS,
      domains: ["operations", "sales"].map((domain) => ({
        domain,
        thresholds: { ...DEFAULTS, ...this.overrides[domain] },
        overridden: Object.keys(this.overrides[domain] ?? {}) as (keyof Thresholds)[],
        can_edit: this.heads.includes(domain),
      })),
      rules_version: "v1@abc",
      rules: [
        { id: "evidence-does-not-reproduce", verdict: "reject", reason: "Re-running the evidence no longer gives its number.", when: { validation: ["mismatch"] } },
        { id: "small-sample", verdict: "hold", reason: "Only {sample_size} records behind it.", when: { sample_size: { lt: "$min_sample" } } },
      ],
    };
  }

  digest(domain: string | null): DigestView {
    const items = this.findings
      .filter((f) => f.verdict !== "reject" && (!domain || f.domain === domain))
      .map((f) => ({
        finding_id: f.id,
        kind: f.kind,
        category: f.category,
        domain: f.domain,
        narration: { ...NARRATION, finding_id: f.id, headline: `About: ${f.title}` },
        impact: f.impact?.amount ?? null,
        confidence: f.confidence,
        verdict: f.verdict,
        validation: f.validation,
      }));
    return {
      title: "Insights digest: findings for 5 Dec 2026",
      domain,
      created_at: T0,
      items,
      money_at_stake: items.reduce((sum, i) => sum + (i.impact ?? 0), 0),
      currency: "INR",
      markdown: "# Insights digest",
    };
  }

  handlers(): HttpHandler[] {
    const api = createApiClient(this.config);
    const at = (path: string) => `*${api.url("insights", path)}`;
    const held: CallView = { decision: "held", reason: "approval_required", message: "held for approval", approval_id: "approval-1" };
    return [
      http.get(at("findings"), ({ request }) => {
        const q = new URL(request.url).searchParams;
        this.requests.push(q);
        const statuses = q.getAll("status");
        const items = this.findings.filter(
          (f) =>
            (!q.get("category") || f.category === q.get("category")) &&
            (!q.get("kind") || f.kind === q.get("kind")) &&
            (!q.get("verdict") || f.verdict === q.get("verdict")) &&
            (!q.get("domain") || f.domain === q.get("domain")) &&
            (statuses.length === 0 || statuses.includes(f.status)),
        );
        return HttpResponse.json({ total: items.length, items });
      }),
      http.get(at("findings/:id/narration"), () => {
        this.narrated += 1;
        return HttpResponse.json(NARRATION);
      }),
      http.get(at("findings/:id"), ({ params }) => {
        const found = this.findings.find((f) => f.id === params.id);
        return found ? HttpResponse.json(found) : HttpResponse.json({ detail: "no finding" }, { status: 404 });
      }),
      http.post(at("findings/:id/ticket"), async ({ params, request }) => {
        this.tickets.push({ id: String(params.id), body: (await request.json()) as Record<string, unknown> });
        return HttpResponse.json(held);
      }),
      http.post(at("findings/:id/:verb"), async ({ params, request }) => {
        const id = String(params.id);
        const verb = String(params.verb);
        this.decisions.push({ id, verb, body: (await request.json()) as Record<string, unknown> });
        const status = verb === "accept" ? "accepted" : verb === "dismiss" ? "dismissed" : undefined;
        this.findings = this.findings.map((f) => (f.id === id && status ? { ...f, status } : f));
        return HttpResponse.json(this.findings.find((f) => f.id === id));
      }),
      http.get(at("digest"), ({ request }) => HttpResponse.json(this.digest(new URL(request.url).searchParams.get("domain")))),
      http.post(at("digest/send"), async ({ request }) => {
        this.sent.push((await request.json()) as Record<string, unknown>);
        return HttpResponse.json(held);
      }),
      http.get(at("thresholds"), () => HttpResponse.json(this.thresholds())),
      http.put(at("thresholds/:domain"), async ({ params, request }) => {
        const domain = String(params.domain);
        const body = (await request.json()) as Record<string, unknown>;
        this.thresholdChanges.push({ domain, body });
        const merged = { ...this.overrides[domain], ...body } as Record<string, unknown>;
        this.overrides[domain] = Object.fromEntries(
          Object.entries(merged).filter(([k, v]) => k !== "note" && v !== null),
        ) as Partial<Thresholds>;
        return HttpResponse.json(this.thresholds());
      }),
      http.delete(at("thresholds/:domain"), ({ params }) => {
        const domain = String(params.domain);
        this.thresholdChanges.push({ domain, body: null });
        this.overrides = Object.fromEntries(Object.entries(this.overrides).filter(([d]) => d !== domain));
        return HttpResponse.json(this.thresholds());
      }),
    ];
  }
}
