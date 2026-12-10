import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BadgeCheck, BookOpen, Boxes, FilePlus2, History, Layers, Plus, RefreshCw, Trash2, TriangleAlert, X } from "lucide-react";
import { createContext, useContext, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "react-router";

import { useApi } from "../../api";
import { useAuth, type Role } from "../../auth";
import { useConfig } from "../../config";
import {
  Alert,
  Badge,
  Button,
  Card,
  controlClass,
  EmptyState,
  errorText,
  Field,
  formatTime,
  KeyValues,
  Loading,
  PageHeader,
  ProgressBar,
  ScrollRegion,
  SearchInput,
  StatTile,
  subPath,
  table,
  Tabs,
} from "../../ui";
import {
  aggregationText,
  auditKey,
  filterText,
  INDEX_KEY,
  isBusy,
  ISSUES_KEY,
  metricRef,
  MODEL_KEY,
  rebuildSummary,
  saveProblems,
  type AuditEntry,
  type Entity,
  type IndexStatus,
  type Issue,
  type Metric,
  type Saved,
  type SemanticModel,
  type Vocabulary,
} from "./api";
import { MetricDrafts } from "./MetricDrafts";

const ENTITY_PARAM = "entity";
const VIEW_PARAM = "view";
const NEW_ENTITY = "__new";
const AUDIT_LIMIT = "50";

/** Who may change the model (EDITORS in app/routers/semantic.py); everyone else reads it. */
const EDITORS: readonly Role[] = ["data_steward", "domain_head", "admin"];

type View = "entities" | "vocabulary" | "issues" | "drafts";
type EntityTab = "metrics" | "dimensions" | "joins" | "definition" | "history";

const TEMPLATE: Entity = {
  name: "new_entity",
  source: "dw_ch",
  table: "silver.table_name",
  domain: "operations",
  primary_key: "id",
  description: "",
  synonyms: [],
  dimensions: [],
  metrics: [{ name: "row_count", aggregation: "count", column: null, filters: [], description: "", synonyms: [], format: "number", certified: false }],
  joins: [],
};

function useEditor() {
  const { hasAnyRole, me } = useAuth();
  return {
    canEdit: hasAnyRole(EDITORS),
    /** Only a Domain Head of the entity's domain certifies its metrics (P2.7). */
    canCertify: (entity: Entity) => (me?.app_roles.includes("domain_head") ?? false) && (me?.domains.includes(entity.domain) ?? false),
  };
}

/** After any change: the model, its issues and every audit trail are stale. */
function useRefresh() {
  const queries = useQueryClient();
  return () => queries.invalidateQueries({ queryKey: ["semantic"] });
}

/** Metrics picked for certifying in bulk (``entity.metric``), kept while moving between
 * entities so a Domain Head can pick across several and certify them in one go. */
interface Selection {
  picked: ReadonlySet<string>;
  toggle: (refs: string[], on: boolean) => void;
  clear: () => void;
}

const SelectionContext = createContext<Selection>({ picked: new Set(), toggle: () => {}, clear: () => {} });

function useSelectionState(): Selection {
  const [picked, setPicked] = useState<ReadonlySet<string>>(new Set());
  return {
    picked,
    toggle: (refs, on) =>
      setPicked((current) => {
        const next = new Set(current);
        for (const ref of refs) {
          if (on) next.add(ref);
          else next.delete(ref);
        }
        return next;
      }),
    clear: () => setPicked(new Set()),
  };
}

/** The selected metrics' certification, all at once: one request, one note, one index
 * refresh after it (the server's ``POST /semantic/certifications``). */
function BulkCertifyBar({ model, onDone }: { model: SemanticModel; onDone: (message: string) => void }) {
  const api = useApi();
  const refresh = useRefresh();
  const { picked, clear } = useContext(SelectionContext);
  const [note, setNote] = useState("");
  const refs = [...picked].map((ref) => {
    const [entity = "", metric = ""] = ref.split(".");
    return { entity, metric };
  });
  const certifiedNow = new Set(
    model.entities.flatMap((e) => e.metrics.filter((m) => m.certified).map((m) => metricRef(e.name, m.name))),
  );
  const toCertify = refs.filter((r) => !certifiedNow.has(metricRef(r.entity, r.metric))).length;
  const entities = new Set(refs.map((r) => r.entity)).size;
  const bulk = useMutation({
    mutationFn: (certified: boolean) => api.postJson<Metric[]>("semantic", "certifications", { certified, note, metrics: refs }),
    onSuccess: async (metrics, certified) => {
      clear();
      setNote("");
      onDone(`${certified ? "Certified" : "Withdrew certification of"} ${metrics.length} metric${metrics.length === 1 ? "" : "s"}. The search index is refreshing once for the whole batch.`);
      await refresh();
    },
  });
  if (picked.size === 0) return null;
  return (
    <div
      role="region"
      aria-label="Bulk certification"
      className="sticky top-14 z-[15] flex flex-wrap items-end gap-3 rounded-lg border border-accent/40 bg-surface px-4 py-3 shadow-md"
    >
      <p className="text-sm text-fg">
        <span className="font-medium">{picked.size}</span> metric{picked.size === 1 ? "" : "s"} selected
        {entities > 1 && <> across {entities} entities</>}
        {toCertify < picked.size && <span className="text-muted"> · {picked.size - toCertify} already certified</span>}
      </p>
      <div className="min-w-64 flex-1">
        <Note value={note} onChange={setNote} label="Note for all of them (kept in the history)" />
      </div>
      <Button variant="primary" icon={BadgeCheck} disabled={bulk.isPending || toCertify === 0} onClick={() => bulk.mutate(true)}>
        {bulk.isPending ? "Saving…" : `Certify ${toCertify}`}
      </Button>
      <Button disabled={bulk.isPending || toCertify === picked.size} onClick={() => bulk.mutate(false)}>
        Withdraw {picked.size - toCertify}
      </Button>
      <Button icon={X} disabled={bulk.isPending} onClick={clear}>
        Clear
      </Button>
      {bulk.isError && (
        <div className="w-full">
          <Problems error={bulk.error} />
        </div>
      )}
    </div>
  );
}

/** Where the latest index refresh stands, polled while one runs (``GET /semantic/index/rebuild``). */
function useIndexStatus(enabled: boolean) {
  const api = useApi();
  const { ui } = useConfig();
  return useQuery({
    queryKey: INDEX_KEY,
    queryFn: () => api.getJson<IndexStatus>("semantic", "index/rebuild"),
    enabled,
    refetchInterval: (query) => (isBusy(query.state.data) ? ui.progressPollMs : false),
  });
}

function RebuildProgress({ status }: { status: IndexStatus }) {
  const label = status.state === "queued" ? "Waiting to start…" : status.stage || "Starting…";
  return (
    <Card>
      <div className="space-y-2" aria-live="polite">
        <div className="flex items-baseline justify-between gap-3 text-sm">
          <span className="font-medium text-fg">{status.values ? "Rebuilding the indexes" : "Refreshing the search cards"}</span>
          <span className="text-muted">
            {label}
            {status.total > 0 && ` · ${status.done} of ${status.total}`}
          </span>
        </div>
        <ProgressBar percent={status.percent} label="Index rebuild progress" />
      </div>
    </Card>
  );
}

function IssueList({ issues, title }: { issues: Issue[]; title?: string }) {
  if (issues.length === 0) return null;
  return (
    <ul aria-label={title ?? "Issues"} className="space-y-1.5">
      {issues.map((issue, i) => (
        <li key={`${issue.code}-${issue.entity ?? ""}-${issue.member ?? ""}-${i}`} className="flex items-start gap-2 text-sm">
          <Badge tone={issue.severity === "error" ? "danger" : "warning"}>{issue.severity}</Badge>
          <span className="text-fg">
            {issue.entity && (
              <code className="mr-1 text-xs text-muted">
                {issue.entity}
                {issue.member ? `.${issue.member}` : ""}
              </code>
            )}
            {issue.message}
          </span>
        </li>
      ))}
    </ul>
  );
}

function Problems({ error }: { error: unknown }) {
  const problems = saveProblems(error);
  if (!problems) return null;
  return (
    <Alert>
      <p>{problems.message}</p>
      {problems.issues.length > 0 && (
        <div className="mt-2">
          <IssueList issues={problems.issues} title="Why it was refused" />
        </div>
      )}
    </Alert>
  );
}

function Note({ value, onChange, label = "Note (why, kept in the history)" }: { value: string; onChange: (v: string) => void; label?: string }) {
  return (
    <Field label={label}>
      <input className={controlClass} value={value} maxLength={2000} onChange={(e) => onChange(e.target.value)} />
    </Field>
  );
}

// ------------------------------------------------------------------ entity list

function EntityList({
  model,
  issues,
  selected,
  onSelect,
}: {
  model: SemanticModel;
  issues: Issue[];
  selected: string | null;
  onSelect: (name: string) => void;
}) {
  const [filter, setFilter] = useState("");
  const needle = filter.trim().toLowerCase();
  const shown = model.entities.filter(
    (e) =>
      !needle ||
      e.name.includes(needle) ||
      e.table.toLowerCase().includes(needle) ||
      e.description.toLowerCase().includes(needle) ||
      e.synonyms.some((s) => s.toLowerCase().includes(needle)) ||
      e.metrics.some((m) => m.name.includes(needle)) ||
      e.dimensions.some((d) => d.name.includes(needle)),
  );
  const domains = [...new Set(shown.map((e) => e.domain))].sort();
  const errorsOf = (name: string) => issues.filter((i) => i.entity === name && i.severity === "error").length;
  return (
    <nav aria-label="Entities" className="flex min-h-0 flex-col">
      <div className="space-y-2 border-b border-border p-3">
        <SearchInput label="Find an entity" value={filter} onChange={setFilter} placeholder="Name, table, metric or synonym" />
        <p className="text-xs text-muted">
          {shown.length} of {model.entities.length} entities
        </p>
      </div>
      <div className="max-h-[calc(100vh-22rem)] min-h-64 space-y-3 overflow-y-auto p-2">
        {domains.map((domain) => (
          <div key={domain} className="space-y-0.5">
            <h2 className="px-2 pt-1 text-[0.6875rem] font-semibold tracking-wider text-subtle uppercase">{domain}</h2>
            <ul className="space-y-0.5">
              {shown
                .filter((e) => e.domain === domain)
                .map((e) => {
                  const active = selected === e.name;
                  const certified = e.metrics.filter((m) => m.certified).length;
                  const broken = errorsOf(e.name);
                  return (
                    <li key={e.name}>
                      <button
                        type="button"
                        onClick={() => onSelect(e.name)}
                        aria-current={active ? "true" : undefined}
                        className={`w-full rounded-md px-2 py-1.5 text-left ${active ? "bg-accent-soft ring-1 ring-accent/30" : "hover:bg-surface-muted"}`}
                      >
                        <span className={`flex items-center gap-1.5 truncate font-mono text-xs ${active ? "text-accent" : "text-fg"}`}>
                          {e.name}
                          {broken > 0 && <TriangleAlert aria-label={`${broken} errors`} className="size-3.5 text-danger" />}
                        </span>
                        <span className="block text-xs text-muted">
                          {e.metrics.length} metrics · {e.dimensions.length} dimensions · {certified} certified
                        </span>
                      </button>
                    </li>
                  );
                })}
            </ul>
          </div>
        ))}
        {shown.length === 0 && <p className="px-2 py-6 text-center text-sm text-muted">No entity matches.</p>}
      </div>
    </nav>
  );
}

// ------------------------------------------------------------------ metrics

function CertifyControl({ entity, metric }: { entity: Entity; metric: Metric }) {
  const api = useApi();
  const refresh = useRefresh();
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState("");
  const certify = useMutation({
    mutationFn: (certified: boolean) =>
      api.postJson<Metric>("semantic", subPath("entities", entity.name, "metrics", metric.name, "certification"), { certified, note }),
    onSuccess: async () => {
      setOpen(false);
      setNote("");
      await refresh();
    },
  });
  const verb = metric.certified ? "Withdraw" : "Certify";
  if (!open) {
    return (
      <Button size="sm" variant={metric.certified ? "secondary" : "primary"} onClick={() => setOpen(true)} aria-label={`${verb} ${metric.name}`}>
        {verb}
      </Button>
    );
  }
  return (
    <div role="group" aria-label={`${verb} ${metric.name}`} className="flex min-w-64 flex-col gap-2">
      <Note value={note} onChange={setNote} />
      <div className="flex gap-2">
        <Button size="sm" variant="primary" disabled={certify.isPending} onClick={() => certify.mutate(!metric.certified)}>
          {metric.certified ? "Withdraw certification" : "Certify"}
        </Button>
        <Button size="sm" onClick={() => setOpen(false)}>
          Cancel
        </Button>
      </div>
      <Problems error={certify.error} />
    </div>
  );
}

function MetricsTable({ entity }: { entity: Entity }) {
  const { canCertify } = useEditor();
  const { picked, toggle } = useContext(SelectionContext);
  const certifier = canCertify(entity);
  if (entity.metrics.length === 0) return <p className="text-sm text-muted">No metrics.</p>;
  const refs = entity.metrics.map((m) => metricRef(entity.name, m.name));
  const allOn = refs.every((r) => picked.has(r));
  const someOn = !allOn && refs.some((r) => picked.has(r));
  const uncertified = entity.metrics.filter((m) => !m.certified).map((m) => metricRef(entity.name, m.name));
  return (
    <ScrollRegion label="Metrics table" className="rounded-md border border-border">
      <table aria-label="Metrics" className={table.table}>
        <thead className={table.head}>
          <tr>
            {certifier && (
              <th className={`${table.th} w-10`}>
                <input
                  type="checkbox"
                  aria-label={`Select every metric of ${entity.name}`}
                  checked={allOn}
                  ref={(el) => {
                    if (el) el.indeterminate = someOn;
                  }}
                  onChange={(e) => toggle(refs, e.target.checked)}
                  className="accent-accent"
                />
              </th>
            )}
            <th className={table.th}>
              Metric
              {certifier && uncertified.length > 0 && (
                <button
                  type="button"
                  className="ml-2 text-xs font-normal text-accent hover:underline"
                  onClick={() => toggle(uncertified, true)}
                >
                  select the {uncertified.length} not yet certified
                </button>
              )}
            </th>
            <th className={table.th}>Definition</th>
            <th className={table.th}>Description</th>
            <th className={table.th}>Certified</th>
            {certifier && <th className={table.th}>Domain Head</th>}
          </tr>
        </thead>
        <tbody>
          {entity.metrics.map((m) => (
            <tr key={m.name} className={table.row}>
              {certifier && (
                <td className={table.td}>
                  <input
                    type="checkbox"
                    aria-label={`Select ${m.name}`}
                    checked={picked.has(metricRef(entity.name, m.name))}
                    onChange={(e) => toggle([metricRef(entity.name, m.name)], e.target.checked)}
                    className="accent-accent"
                  />
                </td>
              )}
              <th scope="row" className={`${table.td} text-left font-normal`}>
                <span className="font-mono text-xs font-medium text-fg">{m.name}</span>
                {m.synonyms.length > 0 && <span className="block text-xs text-muted">also: {m.synonyms.join(", ")}</span>}
              </th>
              <td className={table.td}>
                <code className="text-xs text-fg">{aggregationText(m)}</code>
                {m.filters.map((f) => (
                  <span key={filterText(f)} className="block text-xs text-muted">
                    where {filterText(f)}
                  </span>
                ))}
                {m.format !== "number" && (
                  <span className="mt-1 block">
                    <Badge>{m.format}</Badge>
                  </span>
                )}
              </td>
              <td className={`${table.td} max-w-md text-fg`}>{m.description || <span className="text-subtle">—</span>}</td>
              <td className={table.td}>
                {m.certified ? (
                  <Badge tone="success">
                    <BadgeCheck aria-hidden className="mr-1 inline size-3.5" />
                    certified
                  </Badge>
                ) : (
                  <span className="text-xs text-subtle">not yet</span>
                )}
              </td>
              {certifier && (
                <td className={table.td}>
                  <CertifyControl entity={entity} metric={m} />
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </ScrollRegion>
  );
}

function DimensionsTable({ entity }: { entity: Entity }) {
  if (entity.dimensions.length === 0) return <p className="text-sm text-muted">No dimensions.</p>;
  return (
    <ScrollRegion label="Dimensions table" className="rounded-md border border-border">
      <table aria-label="Dimensions" className={table.table}>
        <thead className={table.head}>
          <tr>
            <th className={table.th}>Dimension</th>
            <th className={table.th}>Column</th>
            <th className={table.th}>Type</th>
            <th className={table.th}>Description</th>
          </tr>
        </thead>
        <tbody>
          {entity.dimensions.map((d) => (
            <tr key={d.name} className={table.row}>
              <th scope="row" className={`${table.td} text-left font-normal`}>
                <span className="font-mono text-xs font-medium text-fg">{d.name}</span>
                {d.synonyms.length > 0 && <span className="block text-xs text-muted">also: {d.synonyms.join(", ")}</span>}
              </th>
              <td className={table.td}>
                <code className="text-xs text-muted">{d.column}</code>
              </td>
              <td className={table.td}>
                <Badge tone="accent">{d.type}</Badge>
              </td>
              <td className={`${table.td} max-w-md text-fg`}>{d.description || <span className="text-subtle">—</span>}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </ScrollRegion>
  );
}

function JoinsTable({ entity, model, onSelect }: { entity: Entity; model: SemanticModel; onSelect: (name: string) => void }) {
  const incoming = model.entities.flatMap((e) => e.joins.filter((j) => j.to === entity.name).map((j) => ({ from: e.name, join: j })));
  const rows = [
    ...entity.joins.map((j) => ({ other: j.to, direction: "to", keys: j.keys.map((k) => `${entity.name}.${k.column} = ${j.to}.${k.to_column}`), relationship: j.relationship })),
    ...incoming.map(({ from, join }) => ({
      other: from,
      direction: "from",
      keys: join.keys.map((k) => `${from}.${k.column} = ${entity.name}.${k.to_column}`),
      relationship: join.relationship,
    })),
  ];
  if (rows.length === 0) return <p className="text-sm text-muted">No joins to or from {entity.name}.</p>;
  return (
    <ScrollRegion label="Joins table" className="rounded-md border border-border">
      <table aria-label="Joins" className={table.table}>
        <thead className={table.head}>
          <tr>
            <th className={table.th}>Entity</th>
            <th className={table.th}>Direction</th>
            <th className={table.th}>On</th>
            <th className={table.th}>Relationship</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={`${r.direction}-${r.other}`} className={table.row}>
              <td className={table.td}>
                <button type="button" className="font-mono text-xs text-accent hover:underline" onClick={() => onSelect(r.other)}>
                  {r.other}
                </button>
              </td>
              <td className={`${table.td} text-xs text-muted`}>{r.direction === "to" ? "declared here" : `declared on ${r.other}`}</td>
              <td className={table.td}>
                {r.keys.map((k) => (
                  <code key={k} className="block text-xs text-fg">
                    {k}
                  </code>
                ))}
              </td>
              <td className={table.td}>
                <Badge>{r.relationship.replaceAll("_", " ")}</Badge>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </ScrollRegion>
  );
}

// ------------------------------------------------------------------ editing

/**
 * The entity's whole definition as JSON. Saving replaces it (PUT); the server refuses one that
 * would leave the model with errors and says why. Changing a certified metric's definition
 * withdraws its certification (the server warns).
 */
function DefinitionEditor({
  entity,
  isNew,
  onSaved,
  onDeleted,
}: {
  entity: Entity;
  isNew: boolean;
  onSaved: (name: string) => void;
  onDeleted: () => void;
}) {
  const api = useApi();
  const refresh = useRefresh();
  const [text, setText] = useState(() => JSON.stringify(entity, null, 2));
  const [note, setNote] = useState("");
  const [warnings, setWarnings] = useState<Issue[] | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const parsed = useMemo((): { value: Entity | null; error: string | null } => {
    try {
      const value = JSON.parse(text) as Entity;
      if (typeof value !== "object" || value === null || typeof value.name !== "string" || !value.name) {
        return { value: null, error: "The definition needs a name." };
      }
      return { value, error: null };
    } catch (e) {
      return { value: null, error: `Not valid JSON: ${(e as Error).message}` };
    }
  }, [text]);
  const renamed = !isNew && parsed.value !== null && parsed.value.name !== entity.name;
  const query = note ? `?${new URLSearchParams({ note }).toString()}` : "";
  const save = useMutation({
    mutationFn: (value: Entity) => api.putJson<Saved>("semantic", `${subPath("entities", value.name)}${query}`, value),
    onSuccess: async (saved, value) => {
      setWarnings(saved.warnings);
      setNote("");
      await refresh();
      onSaved(value.name);
    },
  });
  const remove = useMutation({
    mutationFn: () => api.request<null>("DELETE", "semantic", `${subPath("entities", entity.name)}${query}`),
    onSuccess: async () => {
      onDeleted();
      await refresh();
    },
  });
  return (
    <div className="space-y-3">
      <p className="text-sm text-muted">
        {isNew
          ? "Describe the new entity: its table, the domain that owns it, and its dimensions, metrics and joins. It must validate against the catalog to be saved."
          : "The whole definition. Saving replaces it; a definition that leaves the model with errors is refused. Changing a certified metric withdraws its certification."}
      </p>
      <label className="flex flex-col gap-1">
        <span className="text-xs font-medium text-muted">Definition (JSON)</span>
        <textarea
          className={`${controlClass} h-auto min-h-[24rem] py-2 font-mono text-xs leading-relaxed`}
          spellCheck={false}
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            setWarnings(null);
          }}
        />
      </label>
      {parsed.error && <p className="text-sm text-danger">{parsed.error}</p>}
      {renamed && <p className="text-sm text-danger">Renaming isn&apos;t a save: create the new entity and delete this one.</p>}
      <Note value={note} onChange={setNote} />
      <div className="flex flex-wrap items-center gap-2">
        <Button variant="primary" disabled={!parsed.value || renamed || save.isPending} onClick={() => parsed.value && save.mutate(parsed.value)}>
          {isNew ? "Create entity" : "Save changes"}
        </Button>
        <Button
          onClick={() => {
            setText(JSON.stringify(entity, null, 2));
            save.reset();
            setWarnings(null);
          }}
        >
          Discard edits
        </Button>
        {!isNew &&
          (confirmDelete ? (
            <span role="group" aria-label="Confirm delete" className="flex items-center gap-2">
              <span className="text-sm text-danger">Delete {entity.name}? Questions about it stop working.</span>
              <Button variant="danger" icon={Trash2} disabled={remove.isPending} onClick={() => remove.mutate()}>
                Delete
              </Button>
              <Button onClick={() => setConfirmDelete(false)}>Keep it</Button>
            </span>
          ) : (
            <Button icon={Trash2} onClick={() => setConfirmDelete(true)}>
              Delete entity
            </Button>
          ))}
      </div>
      <Problems error={save.error ?? remove.error} />
      {warnings && (
        <Alert tone="success">
          <p>Saved. The cards and the Cube model update in the background.</p>
          {warnings.length > 0 && (
            <div className="mt-2">
              <IssueList issues={warnings} title="Warnings" />
            </div>
          )}
        </Alert>
      )}
    </div>
  );
}

function AuditTrail({ subject }: { subject: string }) {
  const api = useApi();
  const { ui } = useConfig();
  const trail = useQuery({
    queryKey: auditKey(subject),
    queryFn: () => api.getJson<AuditEntry[]>("semantic", `audit?${new URLSearchParams({ subject, limit: AUDIT_LIMIT }).toString()}`),
  });
  if (trail.isPending) return <Loading>Loading history…</Loading>;
  if (trail.isError) return <Alert>{errorText(trail.error)}</Alert>;
  if (trail.data.length === 0) {
    return (
      <EmptyState icon={History} title="No changes recorded">
        Changes made here, and certifications, are recorded with who made them and why.
      </EmptyState>
    );
  }
  return (
    <ol aria-label="History" className="space-y-2">
      {trail.data.map((e) => (
        <li key={e.entry_id} className="rounded-md border border-border px-3 py-2">
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <Badge tone={e.action.includes("certify") ? "success" : e.action.endsWith("delete") ? "danger" : "accent"}>
              {e.action.replace("semantic.", "").replaceAll(".", " ")}
            </Badge>
            <code className="text-xs text-fg">{e.subject}</code>
            <span className="text-xs text-muted">
              {e.actor} · {formatTime(e.at, ui.defaultLocale)}
            </span>
          </div>
          {e.note && <p className="mt-1 text-sm text-fg">{e.note}</p>}
        </li>
      ))}
    </ol>
  );
}

// ------------------------------------------------------------------ entity panel

function EntityPanel({
  entity,
  model,
  issues,
  onSelect,
  onDeleted,
}: {
  entity: Entity;
  model: SemanticModel;
  issues: Issue[];
  onSelect: (name: string) => void;
  onDeleted: () => void;
}) {
  const { canEdit } = useEditor();
  const [tab, setTab] = useState<EntityTab>("metrics");
  const own = issues.filter((i) => i.entity === entity.name);
  const joins = entity.joins.length + model.entities.reduce((n, e) => n + e.joins.filter((j) => j.to === entity.name).length, 0);
  const tabs: { value: EntityTab; label: string; count?: number }[] = [
    { value: "metrics", label: "Metrics", count: entity.metrics.length },
    { value: "dimensions", label: "Dimensions", count: entity.dimensions.length },
    { value: "joins", label: "Joins", count: joins },
    ...(canEdit
      ? [
          { value: "definition" as const, label: "Edit definition" },
          { value: "history" as const, label: "History" },
        ]
      : []),
  ];
  return (
    <article aria-label={entity.name} className="rounded-lg border border-border bg-surface shadow-xs">
      <header className="space-y-3 border-b border-border px-5 py-4">
        <div className="flex flex-wrap items-center gap-2">
          <Boxes aria-hidden className="size-4 text-muted" />
          <h2 className="font-mono text-lg font-semibold text-fg">{entity.name}</h2>
          <Badge tone="accent">{entity.domain}</Badge>
          <Badge>{entity.source}</Badge>
        </div>
        {entity.description && <p className="max-w-3xl text-sm text-fg">{entity.description}</p>}
        <KeyValues
          items={[
            ["Table", <code key="t">{entity.table}</code>],
            ["Primary key", <code key="k">{entity.primary_key}</code>],
            ["Also called", entity.synonyms.join(", ") || "—"],
            ["Certified metrics", `${entity.metrics.filter((m) => m.certified).length} of ${entity.metrics.length}`],
          ]}
        />
        {own.length > 0 && (
          <div className="rounded-md border border-warning/30 bg-warning-soft px-3 py-2">
            <IssueList issues={own} title={`Issues in ${entity.name}`} />
          </div>
        )}
      </header>
      <div className="space-y-4 px-5 pt-3 pb-5">
        <Tabs<EntityTab> label="Entity details" value={tab} onChange={setTab} tabs={tabs} />
        {tab === "metrics" && <MetricsTable entity={entity} />}
        {tab === "dimensions" && <DimensionsTable entity={entity} />}
        {tab === "joins" && <JoinsTable entity={entity} model={model} onSelect={onSelect} />}
        {tab === "definition" && <DefinitionEditor entity={entity} isNew={false} onSaved={onSelect} onDeleted={onDeleted} />}
        {tab === "history" && <AuditTrail subject={entity.name} />}
      </div>
    </article>
  );
}

// ------------------------------------------------------------------ vocabulary

function VocabularyEditor({ model }: { model: SemanticModel }) {
  const api = useApi();
  const refresh = useRefresh();
  const { canEdit } = useEditor();
  const [rows, setRows] = useState(() => Object.entries(model.vocabulary.terms).sort(([a], [b]) => a.localeCompare(b)));
  const [note, setNote] = useState("");
  const [filter, setFilter] = useState("");
  const [saved, setSaved] = useState<Issue[] | null>(null);
  const targets = useMemo(
    () => model.entities.flatMap((e) => [e.name, ...e.metrics.map((m) => `${e.name}.${m.name}`), ...e.dimensions.map((d) => `${e.name}.${d.name}`)]),
    [model],
  );
  const known = new Set(targets);
  const terms = rows.map(([t]) => t.trim()).filter(Boolean);
  const duplicate = terms.find((t, i) => terms.indexOf(t) !== i);
  const query = note ? `?${new URLSearchParams({ note }).toString()}` : "";
  const save = useMutation({
    mutationFn: (body: Vocabulary) => api.putJson<Saved>("semantic", `vocabulary${query}`, body),
    onSuccess: async (result) => {
      setSaved(result.warnings);
      setNote("");
      await refresh();
    },
  });
  const needle = filter.trim().toLowerCase();
  const update = (index: number, at: 0 | 1, value: string) => {
    setSaved(null);
    setRows((current) => current.map((row, i) => (i === index ? ((at === 0 ? [value, row[1]] : [row[0], value]) as [string, string]) : row)));
  };
  return (
    <Card
      title="Vocabulary"
      description="Business terms and the entity or member each one means, so a question in the company's words finds the right metric."
    >
      <div className="space-y-3">
        <SearchInput label="Find a term" value={filter} onChange={setFilter} placeholder="Term or what it means" className="w-72" />
        <datalist id="semantic-targets">
          {targets.map((t) => (
            <option key={t} value={t} />
          ))}
        </datalist>
        <ScrollRegion label="Vocabulary table" className="rounded-md border border-border">
          <table aria-label="Vocabulary" className={table.table}>
            <thead className={table.head}>
              <tr>
                <th className={table.th}>Term</th>
                <th className={table.th}>Means</th>
                {canEdit && <th className={table.th}>
                  <span className="sr-only">Remove</span>
                </th>}
              </tr>
            </thead>
            <tbody>
              {rows.map(([term, target], index) =>
                needle && !term.toLowerCase().includes(needle) && !target.toLowerCase().includes(needle) ? null : (
                  <tr key={index} className={table.row}>
                    <td className={table.td}>
                      {canEdit ? (
                        <input aria-label={`Term ${index + 1}`} className={`${controlClass} w-full`} value={term} onChange={(e) => update(index, 0, e.target.value)} />
                      ) : (
                        <span className="text-fg">{term}</span>
                      )}
                    </td>
                    <td className={table.td}>
                      {canEdit ? (
                        <input
                          aria-label={`Meaning of ${term || `term ${index + 1}`}`}
                          list="semantic-targets"
                          className={`${controlClass} w-full font-mono text-xs`}
                          value={target}
                          onChange={(e) => update(index, 1, e.target.value)}
                        />
                      ) : (
                        <code className="text-xs text-fg">{target}</code>
                      )}
                      {target && !known.has(target) && <span className="mt-1 block text-xs text-danger">Not an entity or member in the model.</span>}
                    </td>
                    {canEdit && (
                      <td className={table.td}>
                        <Button
                          size="sm"
                          icon={Trash2}
                          aria-label={`Remove ${term || `term ${index + 1}`}`}
                          onClick={() => {
                            setSaved(null);
                            setRows((current) => current.filter((_, i) => i !== index));
                          }}
                        />
                      </td>
                    )}
                  </tr>
                ),
              )}
            </tbody>
          </table>
          {rows.length === 0 && <p className="px-3 py-6 text-center text-sm text-muted">No terms yet.</p>}
        </ScrollRegion>
        {canEdit && (
          <div className="space-y-3">
            <Button icon={Plus} onClick={() => setRows((current) => [...current, ["", ""]])}>
              Add term
            </Button>
            {duplicate && <p className="text-sm text-danger">&quot;{duplicate}&quot; is listed twice.</p>}
            <Note value={note} onChange={setNote} />
            <Button
              variant="primary"
              disabled={Boolean(duplicate) || save.isPending}
              onClick={() =>
                save.mutate({ terms: Object.fromEntries(rows.map(([t, v]) => [t.trim(), v.trim()]).filter(([t, v]) => t && v)) })
              }
            >
              Save vocabulary
            </Button>
            <Problems error={save.error} />
            {saved && (
              <Alert tone="success">
                <p>Vocabulary saved.</p>
                {saved.length > 0 && (
                  <div className="mt-2">
                    <IssueList issues={saved} title="Warnings" />
                  </div>
                )}
              </Alert>
            )}
          </div>
        )}
      </div>
    </Card>
  );
}

// ------------------------------------------------------------------ page

function ModelStats({ model, issues }: { model: SemanticModel; issues: Issue[] }) {
  const metrics = model.entities.flatMap((e) => e.metrics);
  const certified = metrics.filter((m) => m.certified).length;
  const errors = issues.filter((i) => i.severity === "error").length;
  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <StatTile label="Entities" value={String(model.entities.length)} hint={`${new Set(model.entities.map((e) => e.domain)).size} domains`} />
      <StatTile label="Metrics" value={String(metrics.length)} hint={`${model.entities.reduce((n, e) => n + e.dimensions.length, 0)} dimensions`} />
      <StatTile label="Certified metrics" value={`${certified} of ${metrics.length}`} hint="by each domain's Domain Head" tone="success" />
      <StatTile label="Issues" value={String(issues.length)} hint={`${errors} errors, ${issues.length - errors} warnings`} tone={errors ? "danger" : "accent"} />
    </div>
  );
}

/**
 * The semantic layer (P2.11): the entities questions are answered from, their metrics,
 * dimensions and joins, the business vocabulary, and what validation flags. Data stewards,
 * domain heads and admins edit definitions; a Domain Head certifies its domain's metrics.
 */
export function SemanticPage() {
  const api = useApi();
  const { canEdit } = useEditor();
  const [params, setParams] = useSearchParams();
  const [rebuilt, setRebuilt] = useState<string | null>(null);
  const model = useQuery({ queryKey: MODEL_KEY, queryFn: () => api.getJson<SemanticModel>("semantic", "model") });
  const issues = useQuery({ queryKey: ISSUES_KEY, queryFn: () => api.getJson<Issue[]>("semantic", "issues") });
  const queries = useQueryClient();
  const selection = useSelectionState();
  const indexStatus = useIndexStatus(canEdit);
  const busy = isBusy(indexStatus.data);
  const rebuild = useMutation({
    mutationFn: () => api.postJson<IndexStatus>("semantic", "index/rebuild"),
    onSuccess: (status) => {
      setRebuilt(null);
      queries.setQueryData(INDEX_KEY, status); // polling starts at once
    },
  });
  // A run seen under way here that has now ended: say how it went.
  const watching = useRef(false);
  useEffect(() => {
    const status = indexStatus.data;
    if (isBusy(status)) watching.current = true;
    else if (watching.current && status) {
      watching.current = false;
      setRebuilt(status.state === "failed" ? null : rebuildSummary(status.result));
    }
  }, [indexStatus.data]);
  const view = (params.get(VIEW_PARAM) ?? "entities") as View;
  const entities = model.data?.entities ?? [];
  const selected = params.get(ENTITY_PARAM) ?? entities[0]?.name ?? null;
  const entity = entities.find((e) => e.name === selected) ?? null;
  const allIssues = issues.data ?? [];

  const go = (next: { view?: View; entity?: string | null }) => {
    const search = new URLSearchParams();
    const v = next.view ?? view;
    if (v !== "entities") search.set(VIEW_PARAM, v);
    const e = next.entity === undefined ? selected : next.entity;
    if (e) search.set(ENTITY_PARAM, e);
    setParams(search);
  };

  return (
    <section className="space-y-6">
      <PageHeader
        title="Semantic catalog"
        description="The entities questions are answered from: their metrics, dimensions and joins, the business vocabulary, and what validation flags against the catalog."
        actions={
          canEdit && (
            <>
              <Button icon={FilePlus2} onClick={() => go({ view: "entities", entity: NEW_ENTITY })}>
                New entity
              </Button>
              <Button icon={RefreshCw} disabled={rebuild.isPending || busy} onClick={() => rebuild.mutate()}>
                {busy ? "Rebuilding…" : "Rebuild indexes"}
              </Button>
            </>
          )
        }
      />
      {busy && indexStatus.data && <RebuildProgress status={indexStatus.data} />}
      {rebuilt && !busy && <Alert tone="success">{rebuilt}</Alert>}
      {indexStatus.data?.state === "failed" && <Alert>{indexStatus.data.error}</Alert>}
      {rebuild.isError && <Alert>{errorText(rebuild.error)}</Alert>}
      {model.isPending && <Loading>Loading the semantic model…</Loading>}
      {model.isError && <Alert>{errorText(model.error)}</Alert>}
      {issues.isError && <Alert>{errorText(issues.error)}</Alert>}
      {model.isSuccess && (
        <SelectionContext.Provider value={selection}>
          <BulkCertifyBar
            model={model.data}
            onDone={(message) => {
              setRebuilt(message);
              void queries.invalidateQueries({ queryKey: INDEX_KEY });
            }}
          />
          <ModelStats model={model.data} issues={allIssues} />
          <Tabs<View>
            label="Semantic catalog sections"
            value={view}
            onChange={(v) => go({ view: v })}
            tabs={[
              { value: "entities", label: "Entities", count: entities.length },
              { value: "vocabulary", label: "Vocabulary", count: Object.keys(model.data.vocabulary.terms).length },
              { value: "issues", label: "Issues", count: allIssues.length },
              { value: "drafts", label: "Drafts" },
            ]}
          />
          {view === "entities" &&
            (entities.length === 0 && selected !== NEW_ENTITY ? (
              <Card>
                <EmptyState icon={Layers} title="No entities yet">
                  {canEdit ? "Create the first one with New entity." : "A data steward creates them."}
                </EmptyState>
              </Card>
            ) : (
              <div className="grid items-start gap-6 lg:grid-cols-[18rem_minmax(0,1fr)]">
                <div className="overflow-hidden rounded-lg border border-border bg-surface shadow-xs lg:sticky lg:top-20">
                  <EntityList model={model.data} issues={allIssues} selected={selected} onSelect={(name) => go({ entity: name })} />
                </div>
                <div className="min-w-0">
                  {selected === NEW_ENTITY ? (
                    <Card title="New entity">
                      <DefinitionEditor entity={TEMPLATE} isNew onSaved={(name) => go({ entity: name })} onDeleted={() => go({ entity: null })} />
                    </Card>
                  ) : entity ? (
                    <EntityPanel
                      key={entity.name}
                      entity={entity}
                      model={model.data}
                      issues={allIssues}
                      onSelect={(name) => go({ entity: name })}
                      onDeleted={() => go({ entity: null })}
                    />
                  ) : (
                    <Card>
                      <EmptyState icon={Boxes} title={`No entity named ${selected ?? ""}`}>
                        Pick one from the list.
                      </EmptyState>
                    </Card>
                  )}
                </div>
              </div>
            ))}
          {view === "vocabulary" && <VocabularyEditor model={model.data} />}
          {view === "drafts" && <MetricDrafts canEdit={canEdit} />}
          {view === "issues" && (
            <Card title="Issues" description="The whole model checked against the catalog now. Errors block saving the entity they are in; warnings don't.">
              {issues.isPending ? (
                <Loading>Checking the model…</Loading>
              ) : allIssues.length === 0 ? (
                <EmptyState icon={BookOpen} title="No issues">
                  Every entity matches the catalog.
                </EmptyState>
              ) : (
                <IssueList issues={allIssues} />
              )}
            </Card>
          )}
        </SelectionContext.Provider>
      )}
    </section>
  );
}
