/** Metric drafts (P2.6): aggregates people keep computing by hand in the warehouse, drafted
 * from the query log and named by the small model. Editors accept one into its entity
 * (uncertified: a Domain Head certifies it later) or dismiss it for good. */

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ScrollText, Sparkles, X } from "lucide-react";
import { useState } from "react";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import { SOURCES_KEY, type SourceView } from "../sources/api";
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
  Loading,
  Segmented,
  Select,
  subPath,
} from "../../ui";
import {
  DRAFTS_KEY,
  draftRunSummary,
  filterText,
  aggregationText,
  saveProblems,
  type DraftRun,
  type DraftStatus,
  type Metric,
  type MetricDraft,
} from "./api";

const STATUSES: readonly { value: DraftStatus; label: string }[] = [
  { value: "open", label: "Open" },
  { value: "accepted", label: "Accepted" },
  { value: "dismissed", label: "Dismissed" },
];

export function MetricDrafts({ canEdit }: { canEdit: boolean }) {
  const api = useApi();
  const queries = useQueryClient();
  const [status, setStatus] = useState<DraftStatus>("open");
  const [message, setMessage] = useState<string | null>(null);
  const drafts = useQuery({
    queryKey: [...DRAFTS_KEY, status],
    queryFn: () => api.getJson<MetricDraft[]>("semantic", `drafts?status=${status}`),
  });
  const done = (text: string) => {
    setMessage(text);
    void queries.invalidateQueries({ queryKey: ["semantic"] });
  };
  const list = drafts.data ?? [];

  return (
    <Card
      title="Metric drafts"
      description="Aggregates people keep computing by hand in the warehouse, read from its query log. What a draft computes comes from the log; its name and description are suggestions. Accepting adds it to its entity uncertified: the entity's Domain Head certifies it."
      actions={canEdit && <RunDrafting onDone={done} />}
    >
      <div className="space-y-4">
        <Segmented<DraftStatus> label="Draft status" value={status} onChange={setStatus} options={STATUSES} />
        {message && <Alert tone="success">{message}</Alert>}
        {drafts.isPending && <Loading>Loading drafts…</Loading>}
        {drafts.isError && <Alert>{errorText(drafts.error)}</Alert>}
        {drafts.isSuccess && list.length === 0 && (
          <EmptyState icon={ScrollText} title={status === "open" ? "No open drafts" : `No ${status} drafts`}>
            {status === "open" && canEdit
              ? "Draft from logs reads a source's query log for aggregates the model doesn't define yet."
              : "Drafts appear here when a data steward drafts from a source's query log."}
          </EmptyState>
        )}
        <ul className="space-y-3" aria-label="Drafts">
          {list.map((d) => (
            <DraftItem key={d.id} draft={d} canEdit={canEdit && d.status === "open"} onDone={done} />
          ))}
        </ul>
      </div>
    </Card>
  );
}

function RunDrafting({ onDone }: { onDone: (message: string) => void }) {
  const api = useApi();
  const sources = useQuery({ queryKey: SOURCES_KEY, queryFn: () => api.getJson<SourceView[]>("sources") });
  const registered = (sources.data ?? []).filter((s) => s.registered && s.configured);
  const [picked, setPicked] = useState("");
  const source = picked || registered[0]?.source_id || "";
  const run = useMutation({
    mutationFn: () => api.postJson<DraftRun>("semantic", "drafts/run", { source }),
    onSuccess: (result) => onDone(draftRunSummary(result)),
  });
  return (
    <div className="flex flex-wrap items-end gap-2">
      {registered.length > 1 && (
        <Select
          label="Source"
          inline
          value={source}
          onChange={setPicked}
          options={registered.map((s) => ({ value: s.source_id, label: s.source_id }))}
        />
      )}
      <Button icon={Sparkles} disabled={!source || run.isPending} onClick={() => run.mutate()}>
        {run.isPending ? "Drafting…" : "Draft from logs"}
      </Button>
      {run.isError && <span className="text-xs text-danger">{errorText(run.error)}</span>}
    </div>
  );
}

function DraftItem({
  draft,
  canEdit,
  onDone,
}: {
  draft: MetricDraft;
  canEdit: boolean;
  onDone: (message: string) => void;
}) {
  const api = useApi();
  const { ui } = useConfig();
  const [name, setName] = useState(draft.metric.name);
  const [note, setNote] = useState("");
  const path = (action: string) => `drafts/${subPath(draft.id)}/${action}`;
  const accept = useMutation({
    mutationFn: () =>
      api.postJson<Metric>("semantic", path("accept"), {
        name: name.trim() && name.trim() !== draft.metric.name ? name.trim() : null,
        note,
      }),
    onSuccess: (m) => onDone(`${draft.entity}.${m.name} added, uncertified: its Domain Head certifies it.`),
  });
  const dismiss = useMutation({
    mutationFn: () => api.postJson<MetricDraft>("semantic", path("dismiss"), { note }),
    onSuccess: () => onDone(`Dismissed ${draft.entity}.${draft.metric.name}: it won't be drafted again.`),
  });
  const refused = saveProblems(accept.error);
  const m = draft.metric;
  const computes = [aggregationText(m), ...m.filters.map(filterText)].join(" where ");

  return (
    <li className="rounded-lg border border-border bg-surface p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium text-fg">
              {draft.entity}.{draft.accepted_as ?? m.name}
            </span>
            <Badge>{m.format}</Badge>
            {draft.status === "accepted" && <Badge tone="success">accepted</Badge>}
            {draft.status === "dismissed" && <Badge>dismissed</Badge>}
          </div>
          <p className="font-mono text-xs text-muted">{computes}</p>
          {m.description && <p className="text-sm text-fg">{m.description}</p>}
          {m.synonyms.length > 0 && <p className="text-xs text-muted">Also called: {m.synonyms.join(", ")}</p>}
        </div>
        <dl className="grid shrink-0 grid-cols-2 gap-x-4 gap-y-1 text-xs">
          <dt className="text-muted">Queries</dt>
          <dd className="text-right tabular-nums text-fg">{draft.statements}</dd>
          <dt className="text-muted">People</dt>
          <dd className="text-right tabular-nums text-fg">{draft.users}</dd>
          <dt className="text-muted">Last seen</dt>
          <dd className="text-right text-fg">{formatTime(draft.last_seen, ui.defaultLocale)}</dd>
        </dl>
      </div>
      {draft.example && (
        <details className="mt-2 text-xs">
          <summary className="cursor-pointer text-muted">An example query</summary>
          <pre className="mt-1 overflow-x-auto rounded bg-surface-muted p-2 whitespace-pre-wrap text-fg">{draft.example}</pre>
        </details>
      )}
      {draft.status !== "open" && draft.decided_by && (
        <p className="mt-2 text-xs text-muted">
          {draft.status === "accepted" ? "Accepted" : "Dismissed"} by {draft.decided_by} ·{" "}
          {formatTime(draft.decided_at, ui.defaultLocale)}
          {draft.note && ` · ${draft.note}`}
        </p>
      )}
      {canEdit && (
        <div className="mt-3 flex flex-wrap items-end gap-2">
          <Field label="Name">
            <input
              className={controlClass}
              aria-label={`Name for ${draft.entity}.${m.name}`}
              value={name}
              maxLength={64}
              onChange={(e) => setName(e.target.value)}
            />
          </Field>
          <Field label="Note">
            <input
              className={controlClass}
              aria-label={`Note for ${draft.entity}.${m.name}`}
              value={note}
              maxLength={2000}
              onChange={(e) => setNote(e.target.value)}
            />
          </Field>
          <div className="ml-auto flex gap-2">
            <Button icon={X} disabled={dismiss.isPending || accept.isPending} onClick={() => dismiss.mutate()}>
              Dismiss
            </Button>
            <Button
              variant="primary"
              icon={Check}
              disabled={accept.isPending || dismiss.isPending || !name.trim()}
              onClick={() => accept.mutate()}
            >
              Accept
            </Button>
          </div>
        </div>
      )}
      {refused && <Alert>{refused.message}</Alert>}
      {dismiss.isError && <Alert>{errorText(dismiss.error)}</Alert>}
    </li>
  );
}
