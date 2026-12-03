import { http, HttpResponse, type HttpHandler } from "msw";

import { createApiClient } from "../api";
import type { RuntimeConfig } from "../config";
import type { ObjectDetail, ObjectSummary, RelationshipView } from "../features/catalog/api";
import type { ConnectionTest, IngestRun, JobTicket, SourceView } from "../features/sources/api";

const T0 = "2026-12-01T02:00:00Z";

export function sourceView(sourceId: string, extra: Partial<SourceView> = {}): SourceView {
  return {
    source_id: sourceId,
    configured: true,
    adapter: "clickhouse",
    host: "ch.internal",
    port: 8123,
    user: "harness_ro",
    database: ["silver", "bronze"],
    secure: false,
    db_role: "harness_ro",
    analytics_route: null,
    registered: false,
    display_name: null,
    description: "",
    registered_at: null,
    updated_at: null,
    last_run: null,
    ...extra,
  };
}

export function ingestRun(sourceId: string, extra: Partial<IngestRun> = {}): IngestRun {
  return {
    run_id: `run-${Math.random().toString(16).slice(2)}`,
    source_id: sourceId,
    started_at: T0,
    finished_at: T0,
    status: "succeeded",
    schema_hash: "h",
    stats: { objects: 134, processed: 134, new: 134, llm_calls: 0, relationships: 155, profile_failed: 2 },
    error: null,
    ...extra,
  };
}

/** A small slice of the bronze/silver catalog: trips, the fulfilment-centre master, a raw table. */
export function catalogFixture(): { objects: ObjectSummary[]; details: Record<string, ObjectDetail> } {
  const fcJoin: RelationshipView = {
    subject: "silver.sz_trip.fc_code->silver.sz_fc_master.fc_code",
    from_object: "silver.sz_trip",
    from_column: "fc_code",
    to_object: "silver.sz_fc_master",
    to_column: "fc_code",
    cardinality: "many_to_one",
    join: "silver.sz_trip.fc_code = silver.sz_fc_master.fc_code",
    status: "proposed",
    confidence: 0.8,
    evidence: [
      { kind: "name_match", score: 0.6, detail: "fc_code is sz_fc_master's key" },
      { kind: "value_overlap", score: 1, detail: "24 of 24 sampled distinct values are in the parent" },
    ],
  };
  const summary = (namespace: string, name: string, extra: Partial<ObjectSummary> = {}): ObjectSummary => ({
    object_id: `o-${name}`,
    namespace,
    name,
    kind: "table",
    columns: 3,
    grouped_columns: 2,
    described_columns: 1,
    estimated_rows: 90,
    description: null,
    removed: false,
    last_seen_run: "run-1",
    ...extra,
  });
  const trip = summary("silver", "sz_trip", { description: "One row per delivery trip." });
  const fc = summary("silver", "sz_fc_master", { estimated_rows: 24 });
  const raw = summary("bronze", "bz_trip", { kind: "table", grouped_columns: 0, described_columns: 0 });
  const detail = (base: ObjectSummary, extra: Partial<ObjectDetail>): ObjectDetail => ({
    ...base,
    comment: "",
    primary_key: [],
    sort_key: [],
    partition_key: [],
    profiled_at: T0,
    first_seen_run: "run-1",
    column_views: [],
    outgoing: [],
    incoming: [],
    ...extra,
  });
  return {
    objects: [raw, fc, trip],
    details: {
      "silver.sz_trip": detail(trip, {
        primary_key: ["trip_id"],
        sort_key: ["trip_id"],
        column_views: [
          {
            name: "trip_id",
            native_type: "String",
            nullable: false,
            comment: "",
            in_primary_key: true,
            in_sort_key: true,
            profile: {
              column: "trip_id",
              null_fraction: 0,
              distinct_estimate: 90,
              min_value: "TRP00001",
              max_value: "TRP00090",
              top_values: [["TRP00001", 1]],
              sampled_rows: 90,
            },
            group: { group: "id", status: "proposed", confidence: 0.95, updated_by: "rules:column_groups", version: 1 },
            description: null,
            numbers_as_text: false,
          },
          {
            name: "fc_code",
            native_type: "Nullable(String)",
            nullable: true,
            comment: "",
            in_primary_key: false,
            in_sort_key: false,
            profile: {
              column: "fc_code",
              null_fraction: 0.08,
              distinct_estimate: 24,
              min_value: "FC00001",
              max_value: "FC00024",
              top_values: [["FC00003", 7], ["FC00011", 6]],
              sampled_rows: 90,
            },
            group: { group: "id", status: "approved", confidence: 0.7, updated_by: "steward", version: 2 },
            description: {
              text: "Fulfilment centre the trip left from.",
              status: "proposed",
              confidence: 0.5,
              updated_by: "llm:enrichment",
              version: 1,
            },
            numbers_as_text: false,
          },
          {
            name: "close_km",
            native_type: "Nullable(Int32)",
            nullable: true,
            comment: "odometer at close",
            in_primary_key: false,
            in_sort_key: false,
            profile: null,
            group: null,
            description: null,
            numbers_as_text: false,
          },
        ],
        outgoing: [fcJoin],
      }),
      "silver.sz_fc_master": detail(fc, { primary_key: ["fc_code"], incoming: [fcJoin] }),
      "bronze.bz_trip": detail(raw, {}),
    },
  };
}

/** Sources and their catalogs, served through MSW from the route config. */
export class FakeSourcesBackend {
  readonly sources = new Map<string, SourceView>();
  readonly catalog = catalogFixture();
  /** "inline" answers runs at once; "queued" returns a ticket and leaves the run to `finishQueued`. */
  mode: "inline" | "queued" = "inline";
  connection: Omit<ConnectionTest, "source_id" | "checked_at"> = {
    ok: true,
    detail: "ClickHouse 25.8.1, 134 tables in silver, bronze",
    latency_ms: 12,
  };
  runs: { sourceId: string; force: boolean }[] = [];

  constructor(private readonly config: RuntimeConfig) {}

  add(view: SourceView): SourceView {
    this.sources.set(view.source_id, view);
    return view;
  }

  /** A worker finished the queued job: the source now reports a newer run. */
  finishQueued(sourceId: string) {
    const view = this.sources.get(sourceId);
    if (view) this.sources.set(sourceId, { ...view, last_run: ingestRun(sourceId) });
  }

  handlers(): HttpHandler[] {
    const api = createApiClient(this.config);
    const at = (path?: string) => `*${api.url("sources", path)}`;
    const notFound = (detail: string) => HttpResponse.json({ detail }, { status: 404 });
    return [
      http.get(at(), () => HttpResponse.json([...this.sources.values()])),
      http.post(at(), async ({ request }) => {
        const body = (await request.json()) as { source_id: string; display_name: string };
        const view = this.sources.get(body.source_id);
        if (!view) return notFound(`source ${body.source_id} is not configured`);
        const registered = { ...view, registered: true, display_name: body.display_name, registered_at: T0 };
        this.sources.set(body.source_id, registered);
        return HttpResponse.json(registered);
      }),
      http.post(at(":sourceId/test"), ({ params }) =>
        HttpResponse.json({ ...this.connection, source_id: params.sourceId, checked_at: T0 }),
      ),
      http.post(at(":sourceId/runs"), async ({ params, request }) => {
        const sourceId = String(params.sourceId);
        const { force } = (await request.json()) as { force: boolean };
        this.runs.push({ sourceId, force });
        const view = this.sources.get(sourceId);
        if (!view?.registered) return notFound(`register source '${sourceId}' before ingesting it`);
        if (this.mode === "queued") {
          const ticket: JobTicket = { job_id: "job-1", state: "queued", run: null };
          return HttpResponse.json(ticket, { status: 202 });
        }
        const run = ingestRun(sourceId);
        this.sources.set(sourceId, { ...view, last_run: run });
        const ticket: JobTicket = {
          job_id: "inline-1",
          state: "succeeded",
          run: { run, new: [], changed: [], unchanged: 134, removed: [], processed: [] },
        };
        return HttpResponse.json(ticket);
      }),
      http.get(at(":sourceId/objects"), () => HttpResponse.json(this.catalog.objects)),
      http.get(at(":sourceId/objects/:namespace/:name"), ({ params }) => {
        const key = `${String(params.namespace)}.${String(params.name)}`;
        const detail = this.catalog.details[key];
        return detail ? HttpResponse.json(detail) : notFound(`no object ${key}`);
      }),
    ];
  }
}
