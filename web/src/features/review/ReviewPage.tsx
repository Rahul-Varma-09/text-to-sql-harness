import { keepPreviousData, useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ClipboardCheck, MousePointerClick, RefreshCw, X } from "lucide-react";
import { useState } from "react";
import { useSearchParams } from "react-router";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import {
  Alert,
  Badge,
  Button,
  Card,
  controlClass,
  EmptyState,
  errorText,
  formatCount,
  formatPercent,
  formatTime,
  KeyValues,
  Loading,
  LoadingRows,
  Meter,
  PageHeader,
  Pagination,
  Select,
  StatTile,
  StatusBadge,
  subPath,
  table,
  Toolbar,
  type Tone,
} from "../../ui";
import { SOURCES_KEY, type SourceView } from "../sources/api";
import {
  KIND_LABEL,
  REVIEW_KEY,
  evidenceDetail,
  kindLabel,
  proposal,
  show,
  type Decision,
  type DecisionResult,
  type ReviewDiff,
  type ReviewItem,
  type ReviewPage as ReviewPageData,
} from "./api";

const SOURCE_PARAM = "source";
const KIND_PARAM = "kind";
const ITEM_PARAM = "item";
const PAGE_PARAM = "page";
/** Payload fields that are bookkeeping, not what a reviewer judges. */
const HIDDEN_FIELDS = new Set(["input_hash", "stale"]);
const KIND_TONE: Record<string, Tone> = {
  relationship: "accent",
  column_group: "warning",
  description: "success",
  numeric_text: "danger",
};
/** Tile labels: what each kind's items are, plural. */
const KIND_PLURAL: Record<string, string> = {
  relationship: "Joins",
  column_group: "Column groups",
  description: "Descriptions",
  numeric_text: "Numbers as text",
};
const KINDS = Object.keys(KIND_LABEL);

type Selection = Map<string, number>;

/** Selected artifacts with the version the reviewer saw, sent with the decision. */
function useSelection() {
  const [selected, setSelected] = useState<Selection>(new Map());
  const toggle = (item: ReviewItem) =>
    setSelected((current) => {
      const next = new Map(current);
      if (next.has(item.artifact_id)) next.delete(item.artifact_id);
      else next.set(item.artifact_id, item.version);
      return next;
    });
  const setAll = (items: ReviewItem[], on: boolean) =>
    setSelected(on ? new Map(items.map((i) => [i.artifact_id, i.version])) : new Map());
  return { selected, toggle, setAll, clear: () => setSelected(new Map()) };
}

function outcomeText(results: DecisionResult[], decision: Decision): string {
  const count = (outcome: DecisionResult["outcome"]) => results.filter((r) => r.outcome === outcome).length;
  const parts = [`${count("decided")} ${decision === "approve" ? "approved" : "rejected"}`];
  if (count("unchanged")) parts.push(`${count("unchanged")} already decided`);
  if (count("conflict")) parts.push(`${count("conflict")} changed since you saw them (left for another look)`);
  if (count("not_found")) parts.push(`${count("not_found")} no longer exist`);
  return `${parts.join(", ")}.`;
}

function useDecide(onDone: (message: string) => void) {
  const api = useApi();
  const queries = useQueryClient();
  return useMutation({
    mutationFn: ({ decision, selection, note }: { decision: Decision; selection: Selection; note: string }) =>
      api.postJson<DecisionResult[]>("review", "decisions", {
        decision,
        note,
        items: [...selection].map(([artifact_id, version]) => ({ artifact_id, version })),
      }),
    onSuccess: async (results, { decision }) => {
      onDone(outcomeText(results, decision));
      await Promise.all([
        queries.invalidateQueries({ queryKey: REVIEW_KEY }),
        queries.invalidateQueries({ queryKey: ["catalog"] }),
      ]);
    },
  });
}

/** How many items wait in total and per kind, for the summary tiles (a 1-row page each). */
function useKindCounts(sourceId: string): Record<string, number | undefined> {
  const api = useApi();
  const kinds = ["", ...KINDS];
  const results = useQueries({
    queries: kinds.map((kind) => {
      const query = new URLSearchParams({ limit: "1", offset: "0" });
      if (sourceId) query.set("source_id", sourceId);
      if (kind) query.set("kind", kind);
      return {
        queryKey: [...REVIEW_KEY, "count", sourceId, kind],
        queryFn: () => api.getJson<ReviewPageData>("review", `?${query.toString()}`).then((p) => p.total),
      };
    }),
  });
  return Object.fromEntries(kinds.map((kind, i) => [kind, results[i]?.data]));
}

function DecisionBar({
  count,
  pending,
  onDecide,
}: {
  count: number;
  pending: boolean;
  onDecide: (decision: Decision, note: string) => void;
}) {
  const [note, setNote] = useState("");
  const disabled = count === 0 || pending;
  return (
    <div
      role="toolbar"
      aria-label="Decide selected"
      className="flex flex-wrap items-end gap-3 border-b border-border bg-surface-muted/50 px-4 py-3"
    >
      <span className="pb-1.5 text-sm font-medium text-fg">{count} selected</span>
      <label className="flex min-w-48 grow flex-col gap-1">
        <span className="text-xs font-medium text-muted">Note (recorded with each decision)</span>
        <input
          className={controlClass}
          value={note}
          maxLength={2000}
          placeholder="Why, for the audit trail"
          onChange={(e) => setNote(e.target.value)}
        />
      </label>
      <Button variant="danger" icon={X} disabled={disabled} onClick={() => onDecide("reject", note)}>
        Reject
      </Button>
      <Button variant="primary" icon={Check} disabled={disabled} onClick={() => onDecide("approve", note)}>
        Approve
      </Button>
    </div>
  );
}

function QueueTable({
  items,
  loading,
  selected,
  current,
  onToggle,
  onToggleAll,
  onOpen,
}: {
  items: ReviewItem[];
  loading: boolean;
  selected: Selection;
  current: string | null;
  onToggle: (item: ReviewItem) => void;
  onToggleAll: (on: boolean) => void;
  onOpen: (id: string) => void;
}) {
  const { ui } = useConfig();
  const allOn = items.length > 0 && items.every((i) => selected.has(i.artifact_id));
  const someOn = !allOn && items.some((i) => selected.has(i.artifact_id));
  return (
    <div className={table.wrap}>
      <table aria-label="Review queue" aria-busy={loading} className={table.table}>
        <thead className={table.head}>
          <tr>
            <th className={`${table.th} w-10`}>
              <input
                type="checkbox"
                aria-label="Select all on this page"
                checked={allOn}
                ref={(el) => {
                  if (el) el.indeterminate = someOn;
                }}
                onChange={(e) => onToggleAll(e.target.checked)}
                className="accent-accent"
              />
            </th>
            <th className={table.th}>Proposal</th>
            <th className={table.th}>Kind</th>
            <th className={`${table.th} w-32 text-right`}>Confidence</th>
            <th className={`${table.th} text-right`}>Impact</th>
            <th className={`${table.th} text-right`}>Priority</th>
          </tr>
        </thead>
        <tbody>
          {items.map((item) => {
            const active = current === item.artifact_id;
            return (
              <tr
                key={item.artifact_id}
                aria-current={active ? "true" : undefined}
                className={`${table.row} ${active ? "bg-accent-soft/60" : ""}`}
              >
                <td className={table.td}>
                  <input
                    type="checkbox"
                    aria-label={`Select ${item.subject}`}
                    checked={selected.has(item.artifact_id)}
                    onChange={() => onToggle(item)}
                    className="accent-accent"
                  />
                </td>
                <th scope="row" className={`${table.td} max-w-xl text-left font-normal`}>
                  <button
                    type="button"
                    className={`text-left font-medium hover:underline ${active ? "text-accent" : "text-fg"}`}
                    onClick={() => onOpen(item.artifact_id)}
                  >
                    {proposal(item)}
                  </button>
                  <span className="mt-0.5 flex flex-wrap items-center gap-2">
                    <span className="truncate font-mono text-xs text-muted">{item.subject}</span>
                    {item.diff && <Badge tone="warning">changed since {item.diff.since_status}</Badge>}
                  </span>
                </th>
                <td className={table.td}>
                  <Badge tone={KIND_TONE[item.kind] ?? "neutral"}>{kindLabel(item.kind)}</Badge>
                </td>
                <td className={table.num}>
                  <span className="flex flex-col items-end gap-1">
                    <span>{formatPercent(item.confidence, ui.defaultLocale)}</span>
                    {item.confidence !== null && (
                      <span className="w-20">
                        <Meter value={item.confidence} label={`${item.subject} confidence`} />
                      </span>
                    )}
                  </span>
                </td>
                <td className={table.num}>{formatCount(item.impact, ui.defaultLocale)}</td>
                <td className={`${table.num} font-medium text-fg`}>
                  {new Intl.NumberFormat(ui.defaultLocale, { maximumFractionDigits: 1 }).format(item.priority)}
                </td>
              </tr>
            );
          })}
          {loading && items.length === 0 && <LoadingRows columns={6} />}
        </tbody>
      </table>
    </div>
  );
}

const kindWords = (kind: string) => kind.replaceAll("_", " ");

function DiffView({ diff }: { diff: ReviewDiff }) {
  const { ui } = useConfig();
  return (
    <section
      aria-label="Changes since the last decision"
      className="space-y-2 rounded-md border border-warning/30 bg-warning-soft/40 p-3"
    >
      <h3 className="text-sm font-semibold text-fg">Changed since it was {diff.since_status}</h3>
      <p className="text-xs text-muted">
        Version {diff.since_version} was {diff.since_status} by {diff.decided_by} on{" "}
        {formatTime(diff.decided_at, ui.defaultLocale)}.
      </p>
      {diff.changes.length > 0 && (
        <div className="overflow-hidden rounded-md border border-border bg-surface">
          <table aria-label="Field changes" className={table.table}>
            <thead className={table.head}>
              <tr>
                <th className={table.th}>Field</th>
                <th className={table.th}>Before</th>
                <th className={table.th}>After</th>
              </tr>
            </thead>
            <tbody>
              {diff.changes.map((change) => (
                <tr key={change.field} className={table.row}>
                  <th scope="row" className={`${table.td} text-left font-mono text-xs font-normal text-fg`}>
                    {change.field}
                  </th>
                  <td className={`${table.td} text-danger line-through`}>{show(change.before)}</td>
                  <td className={`${table.td} text-fg`}>{show(change.after)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {diff.evidence_added.length > 0 && (
        <p className="text-sm text-fg">New evidence: {diff.evidence_added.map(kindWords).join(", ")}</p>
      )}
      {diff.evidence_removed.length > 0 && (
        <p className="text-sm text-fg">Evidence lost: {diff.evidence_removed.map(kindWords).join(", ")}</p>
      )}
    </section>
  );
}

function ItemPanel({
  id,
  pending,
  onDecide,
}: {
  id: string;
  pending: boolean;
  onDecide: (item: ReviewItem, decision: Decision) => void;
}) {
  const api = useApi();
  const { ui } = useConfig();
  const found = useQuery({
    queryKey: [...REVIEW_KEY, "item", id],
    queryFn: () => api.getJson<ReviewItem>("review", subPath(id)),
  });
  if (found.isPending) return <Loading />;
  if (found.isError) return <Alert>{errorText(found.error)}</Alert>;
  const item = found.data;
  const decided = item.status === "approved" || item.status === "rejected";
  const fields = Object.entries(item.payload).filter(([key]) => !HIDDEN_FIELDS.has(key));
  return (
    <article aria-label={item.subject} className="rounded-lg border border-border bg-surface shadow-xs">
      <header className="space-y-3 border-b border-border px-4 py-4">
        <div className="flex flex-wrap items-center gap-2">
          <Badge tone={KIND_TONE[item.kind] ?? "neutral"}>{kindLabel(item.kind)}</Badge>
          <StatusBadge status={item.status} />
          <span className="text-xs text-muted">
            {item.source_id} · version {item.version}
          </span>
        </div>
        <h2 className="text-base font-semibold break-words text-fg">{proposal(item)}</h2>
        <KeyValues
          items={[
            ["Confidence", formatPercent(item.confidence, ui.defaultLocale)],
            ["Impact", formatCount(item.impact, ui.defaultLocale)],
            ["Proposed by", item.updated_by],
            ["Updated", formatTime(item.updated_at, ui.defaultLocale)],
          ]}
        />
        {item.reason && (
          <p className="rounded-md bg-surface-muted px-3 py-2 text-sm text-fg">Why it is here: {item.reason}</p>
        )}
        <div className="flex gap-2">
          <Button variant="primary" icon={Check} disabled={pending || decided} onClick={() => onDecide(item, "approve")}>
            Approve
          </Button>
          <Button variant="danger" icon={X} disabled={pending || decided} onClick={() => onDecide(item, "reject")}>
            Reject
          </Button>
        </div>
      </header>

      <div className="space-y-5 px-4 py-4">
        {item.diff && <DiffView diff={item.diff} />}

        <section aria-label="Evidence" className="space-y-2">
          <h3 className="text-sm font-semibold text-fg">Evidence</h3>
          {item.evidence.length === 0 ? (
            <p className="text-sm text-muted">No evidence recorded.</p>
          ) : (
            <ul className="divide-y divide-border rounded-md border border-border">
              {item.evidence.map((evidence, index) => (
                <li key={`${evidence.kind}-${index}`} className="space-y-1.5 px-3 py-2.5">
                  <div className="flex items-baseline justify-between gap-2 text-sm">
                    <span className="font-medium text-fg">{kindWords(evidence.kind)}</span>
                    <span data-numeric className="text-xs text-muted">
                      {formatPercent(evidence.score, ui.defaultLocale)}
                    </span>
                  </div>
                  <Meter value={evidence.score} label={`${kindWords(evidence.kind)} score`} />
                  {evidenceDetail(evidence) && <p className="text-xs text-muted">{evidenceDetail(evidence)}</p>}
                </li>
              ))}
            </ul>
          )}
        </section>

        <section aria-label="Proposed values" className="space-y-2">
          <h3 className="text-sm font-semibold text-fg">Proposed values</h3>
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 rounded-md border border-border px-3 py-2.5">
            {fields.map(([key, value]) => (
              <div key={key} className="contents">
                <dt className="font-mono text-xs text-muted">{key}</dt>
                <dd className="font-mono text-xs break-words text-fg">{show(value)}</dd>
              </div>
            ))}
          </dl>
        </section>
      </div>
    </article>
  );
}

/**
 * The review queue (P2.3): what ingestion could not settle on its own, highest
 * impact x uncertainty first. Pick items and approve or reject them together; open one to see
 * its evidence and, for a re-review, what changed since the last decision.
 */
export function ReviewPage() {
  const api = useApi();
  const { ui } = useConfig();
  const [params, setParams] = useSearchParams();
  const [message, setMessage] = useState<string | null>(null);
  const { selected, toggle, setAll, clear } = useSelection();

  const sourceId = params.get(SOURCE_PARAM) ?? "";
  const kind = params.get(KIND_PARAM) ?? "";
  const itemId = params.get(ITEM_PARAM);
  const page = Math.max(0, Number(params.get(PAGE_PARAM) ?? "0") || 0);

  const sources = useQuery({ queryKey: SOURCES_KEY, queryFn: () => api.getJson<SourceView[]>("sources") });
  const registered = (sources.data ?? []).filter((s) => s.registered);
  const query = new URLSearchParams({ limit: String(ui.pageSize), offset: String(page * ui.pageSize) });
  if (sourceId) query.set("source_id", sourceId);
  if (kind) query.set("kind", kind);
  const queue = useQuery({
    queryKey: [...REVIEW_KEY, "page", sourceId, kind, page, ui.pageSize],
    queryFn: () => api.getJson<ReviewPageData>("review", `?${query.toString()}`),
    placeholderData: keepPreviousData, // the list stays while the next page or filter loads
  });
  const counts = useKindCounts(sourceId);
  const decide = useDecide((text) => {
    setMessage(text);
    clear();
  });

  const navigate = (next: Partial<Record<string, string | null>>) => {
    const search = new URLSearchParams(params);
    for (const [key, value] of Object.entries(next)) {
      if (value) search.set(key, value);
      else search.delete(key);
    }
    setParams(search);
  };
  const filter = (next: Partial<Record<string, string | null>>) => {
    clear();
    navigate({ ...next, [PAGE_PARAM]: null, [ITEM_PARAM]: null });
  };

  const total = queue.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / ui.pageSize));
  const items = queue.data?.items ?? [];
  const first = page * ui.pageSize + 1;
  const last = Math.min(total, first + items.length - 1);
  const tile = (value: string, label: string, tone?: Tone) => {
    const count = counts[value];
    return (
      <StatTile
        key={value || "all"}
        label={label}
        value={count === undefined ? "…" : formatCount(count, ui.defaultLocale)}
        tone={tone}
        active={kind === value}
        onClick={() => filter({ [KIND_PARAM]: value || null })}
      />
    );
  };

  return (
    <section className="space-y-6">
      <PageHeader
        title="Review queue"
        description={
          queue.isSuccess && total > 0 ? (
            <>
              {formatCount(total, ui.defaultLocale)} {total === 1 ? "item needs" : "items need"} a decision, highest
              impact × uncertainty first.
            </>
          ) : (
            "What ingestion could not settle on its own, highest impact × uncertainty first."
          )
        }
        actions={
          <Button icon={RefreshCw} onClick={() => void queue.refetch()} disabled={queue.isFetching}>
            Refresh
          </Button>
        }
      />

      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-5">
        {tile("", "All waiting")}
        {KINDS.map((value) => tile(value, KIND_PLURAL[value] ?? kindLabel(value), KIND_TONE[value]))}
      </div>

      <Toolbar>
        <Select
          label="Source"
          value={sourceId}
          onChange={(value) => filter({ [SOURCE_PARAM]: value })}
          options={[
            { value: "", label: "All sources" },
            ...registered.map((s) => ({ value: s.source_id, label: s.display_name ?? s.source_id })),
          ]}
          className="w-56"
        />
        <Select
          label="Kind"
          value={kind}
          onChange={(value) => filter({ [KIND_PARAM]: value })}
          options={[
            { value: "", label: "All kinds" },
            ...Object.entries(KIND_LABEL).map(([value, label]) => ({ value, label })),
          ]}
          className="w-48"
        />
      </Toolbar>

      {message && <Alert tone="success">{message}</Alert>}
      {(queue.isError || decide.isError) && <Alert>{errorText(queue.error ?? decide.error)}</Alert>}
      {queue.isPending && <Loading>Loading the queue…</Loading>}
      {queue.isSuccess && total === 0 && (
        <Card>
          <EmptyState icon={ClipboardCheck} title="Nothing needs a decision">
            Items arrive here when an ingestion run sorts what it proposed and finds something uncertain or
            high-impact.
          </EmptyState>
        </Card>
      )}

      {queue.isSuccess && total > 0 && (
        <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,3fr)_minmax(22rem,2fr)]">
          <div className="space-y-3">
            <div className="overflow-hidden rounded-lg border border-border bg-surface shadow-xs">
              <DecisionBar
                count={selected.size}
                pending={decide.isPending}
                onDecide={(decision, note) => decide.mutate({ decision, selection: selected, note })}
              />
              <QueueTable
                items={items}
                loading={queue.isFetching}
                selected={selected}
                current={itemId}
                onToggle={toggle}
                onToggleAll={(on) => setAll(items, on)}
                onOpen={(id) => navigate({ [ITEM_PARAM]: id })}
              />
            </div>
            <Pagination
              page={page}
              pages={pages}
              summary={`${formatCount(first, ui.defaultLocale)}–${formatCount(last, ui.defaultLocale)} of ${formatCount(total, ui.defaultLocale)}`}
              onPage={(next) => navigate({ [PAGE_PARAM]: next > 0 ? String(next) : null })}
            />
          </div>
          <div className="xl:sticky xl:top-20">
            {itemId ? (
              <ItemPanel
                id={itemId}
                pending={decide.isPending}
                onDecide={(item, decision) =>
                  decide.mutate({ decision, selection: new Map([[item.artifact_id, item.version]]), note: "" })
                }
              />
            ) : (
              <Card>
                <EmptyState icon={MousePointerClick} title="Open an item">
                  Open an item to see its evidence and what changed.
                </EmptyState>
              </Card>
            )}
          </div>
        </div>
      )}
    </section>
  );
}
