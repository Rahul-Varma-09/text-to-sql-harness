import { http, HttpResponse, type HttpHandler } from "msw";

import { createApiClient } from "../api";
import type { RuntimeConfig } from "../config";
import type { AuditEntry, Entity, IndexStatus, Issue, Metric, SemanticModel, Vocabulary } from "../features/semantic/api";

const T0 = "2026-12-01T02:00:00Z";

function metric(name: string, extra: Partial<Metric> = {}): Metric {
  return {
    name,
    aggregation: "count",
    column: null,
    filters: [],
    description: "",
    synonyms: [],
    format: "number",
    certified: false,
    ...extra,
  };
}

/** A slice of the starter model (semantic/model/dw_ch): orders (sales) and vehicles (operations). */
export function modelFixture(): SemanticModel {
  return {
    entities: [
      {
        name: "orders",
        source: "dw_ch",
        table: "silver.order_summary",
        domain: "sales",
        primary_key: "order_id",
        description: "One row per customer order.",
        synonyms: ["sales orders"],
        dimensions: [
          { name: "order_status", column: "order_status", type: "string", description: "Where the order is.", synonyms: [] },
          { name: "order_date", column: "order_date", type: "time", description: "", synonyms: [] },
        ],
        metrics: [
          metric("revenue", {
            aggregation: "sum",
            column: "total_amount",
            filters: [{ dimension: "order_status", op: "not_equals", values: ["Cancelled"] }],
            description: "Billed value of orders that weren't cancelled.",
            synonyms: ["sales"],
            format: "currency",
            certified: true,
          }),
          metric("order_count", { description: "Number of orders." }),
        ],
        joins: [{ to: "vehicles", keys: [{ column: "vehicle_id", to_column: "vehicle_id" }], relationship: "many_to_one" }],
      },
      {
        name: "vehicles",
        source: "dw_ch",
        table: "silver.sz_vehicle",
        domain: "operations",
        primary_key: "vehicle_id",
        description: "One row per delivery vehicle.",
        synonyms: ["fleet"],
        dimensions: [{ name: "city", column: "city", type: "string", description: "", synonyms: [] }],
        metrics: [metric("vehicle_count", { description: "Number of vehicles." })],
        joins: [],
      },
    ],
    vocabulary: { terms: { "gross sales": "orders.revenue", fleet: "vehicles" } },
  };
}

/**
 * An in-memory stand-in for the semantic API (app/routers/semantic.py), served through MSW at
 * the URLs the route config gives. Saves are refused with the server's 422 shape when
 * ``refuseWith`` holds issues; certification checks the caller's domain like the server.
 */
export class FakeSemanticBackend {
  model: SemanticModel = modelFixture();
  issues: Issue[] = [
    { severity: "warning", code: "no_description", entity: "orders", member: "order_date", message: "order_date has no description" },
  ];
  refuseWith: Issue[] = [];
  readonly puts: { name: string; note: string; body: Entity }[] = [];
  readonly deletes: { name: string; note: string }[] = [];
  readonly vocabularies: { note: string; body: Vocabulary }[] = [];
  readonly certifications: { entity: string; metric: string; certified: boolean; note: string }[] = [];
  readonly audit: AuditEntry[] = [
    { entry_id: "a1", at: T0, actor: "user:u-9", action: "semantic.metric.certify", subject: "orders.revenue", details: {}, note: "matches finance" },
  ];
  rebuilds = 0;
  /** Bulk requests (POST /certifications), each with the metrics it named. */
  readonly bulk: { refs: string[]; certified: boolean; note: string }[] = [];
  /** The index refresh: a rebuild is queued, then reports one step of progress per poll. */
  private index: IndexStatus = FakeSemanticBackend.status("idle");

  private static status(state: IndexStatus["state"], extra: Partial<IndexStatus> = {}): IndexStatus {
    return { state, stage: "", done: 0, total: 0, percent: 0, values: true, started_at: null, finished_at: null, result: null, error: "", ...extra };
  }

  private poll(): IndexStatus {
    const now = this.index;
    if (now.state === "queued") this.index = FakeSemanticBackend.status("running", { stage: "Embedding 40 cards", done: 20, total: 53, percent: 38 });
    else if (now.state === "running") {
      this.index = FakeSemanticBackend.status("done", {
        stage: "Done",
        done: 53,
        total: 53,
        percent: 100,
        result: { cards: { cards: 40, embedded: 4, removed: 1, by_kind: {} }, values: { columns: 3, values: 30, embedded: 12, removed: 0 } },
      });
    }
    return now;
  }

  private setCertified(refs: Set<string>, certified: boolean) {
    this.model = {
      ...this.model,
      entities: this.model.entities.map((e) => ({
        ...e,
        metrics: e.metrics.map((m) => (refs.has(`${e.name}.${m.name}`) ? { ...m, certified } : m)),
      })),
    };
  }

  constructor(
    private readonly config: RuntimeConfig,
    /** The domains the signed-in Domain Head heads. */
    private readonly domains: () => string[] = () => ["sales"],
  ) {}

  private refused() {
    return HttpResponse.json(
      { detail: `the semantic model would be invalid: ${this.refuseWith[0]?.message ?? "invalid"}`, issues: this.refuseWith },
      { status: 422 },
    );
  }

  handlers(): HttpHandler[] {
    const api = createApiClient(this.config);
    const at = (path: string) => `*${api.url("semantic", path)}`;
    const note = (request: Request) => new URL(request.url).searchParams.get("note") ?? "";
    return [
      http.get(at("model"), () => HttpResponse.json(this.model)),
      http.get(at("issues"), () => HttpResponse.json(this.issues)),
      http.get(at("audit"), ({ request }) => {
        const subject = new URL(request.url).searchParams.get("subject");
        return HttpResponse.json(this.audit.filter((e) => !subject || e.subject === subject || e.subject.startsWith(`${subject}.`)));
      }),
      http.put(at("entities/:name"), async ({ params, request }) => {
        const body = (await request.json()) as Entity;
        if (this.refuseWith.length) return this.refused();
        this.puts.push({ name: String(params.name), note: note(request), body });
        const others = this.model.entities.filter((e) => e.name !== body.name);
        this.model = { ...this.model, entities: [...others, body] };
        return HttpResponse.json({ warnings: [] });
      }),
      http.delete(at("entities/:name"), ({ params, request }) => {
        this.deletes.push({ name: String(params.name), note: note(request) });
        this.model = { ...this.model, entities: this.model.entities.filter((e) => e.name !== params.name) };
        return new HttpResponse(null, { status: 204 });
      }),
      http.put(at("vocabulary"), async ({ request }) => {
        const body = (await request.json()) as Vocabulary;
        this.vocabularies.push({ note: note(request), body });
        this.model = { ...this.model, vocabulary: body };
        return HttpResponse.json({ warnings: [] });
      }),
      http.post(at("entities/:name/metrics/:metric/certification"), async ({ params, request }) => {
        const body = (await request.json()) as { certified: boolean; note: string };
        const entity = this.model.entities.find((e) => e.name === params.name);
        const found = entity?.metrics.find((m) => m.name === params.metric);
        if (!entity || !found) return HttpResponse.json({ detail: "no such metric" }, { status: 404 });
        if (!this.domains().includes(entity.domain)) {
          return HttpResponse.json({ detail: `only the ${entity.domain} Domain Head certifies it` }, { status: 403 });
        }
        this.certifications.push({ entity: entity.name, metric: found.name, ...body });
        const updated = { ...found, certified: body.certified };
        this.model = {
          ...this.model,
          entities: this.model.entities.map((e) =>
            e === entity ? { ...e, metrics: e.metrics.map((m) => (m === found ? updated : m)) } : e,
          ),
        };
        return HttpResponse.json(updated);
      }),
      http.post(at("certifications"), async ({ request }) => {
        const body = (await request.json()) as { certified: boolean; note: string; metrics: { entity: string; metric: string }[] };
        const found = body.metrics.map(({ entity, metric }) => {
          const e = this.model.entities.find((x) => x.name === entity);
          return { e, m: e?.metrics.find((x) => x.name === metric) };
        });
        if (found.some(({ e, m }) => !e || !m)) return HttpResponse.json({ detail: "no such metric" }, { status: 404 });
        const outside = found.find(({ e }) => e && !this.domains().includes(e.domain));
        if (outside?.e) return HttpResponse.json({ detail: `only the ${outside.e.domain} Domain Head certifies it` }, { status: 403 });
        const refs = body.metrics.map(({ entity, metric }) => `${entity}.${metric}`);
        this.bulk.push({ refs, certified: body.certified, note: body.note });
        this.setCertified(new Set(refs), body.certified);
        this.index = FakeSemanticBackend.status("queued", { values: false });
        return HttpResponse.json(found.map(({ m }) => ({ ...m, certified: body.certified })));
      }),
      http.post(at("index/rebuild"), () => {
        this.rebuilds += 1;
        this.index = FakeSemanticBackend.status("queued");
        return HttpResponse.json(this.index, { status: 202 });
      }),
      http.get(at("index/rebuild"), () => HttpResponse.json(this.poll())),
    ];
  }
}
