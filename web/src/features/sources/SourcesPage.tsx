import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Database, FolderSearch, Play, PlugZap, RefreshCw, RotateCcw } from "lucide-react";
import { useMemo, useState, type FormEvent } from "react";
import { Link } from "react-router";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import {
  Alert,
  Badge,
  Button,
  buttonClass,
  Card,
  controlClass,
  EmptyState,
  errorText,
  Field,
  formatCount,
  formatTime,
  Loading,
  PageHeader,
  SearchInput,
  Segmented,
  StatTile,
  StatusBadge,
  subPath,
  Toolbar,
} from "../../ui";
import { SOURCES_KEY, type ConnectionTest, type IngestRun, type JobTicket, type SourceView } from "./api";

/** Run statistics worth showing, in this order, when the run reports them. */
const RUN_STATS = [
  ["objects", "objects"],
  ["processed", "processed"],
  ["new", "new"],
  ["changed", "changed"],
  ["removed", "removed"],
  ["relationships", "relationships"],
  ["enriched", "enriched"],
  ["llm_calls", "LLM calls"],
  ["profile_failed", "unreadable objects"],
  ["enrich_failed", "enrichment failures"],
] as const;

type Show = "all" | "registered" | "unregistered" | "attention";

/** ``user@host:port``, the databases, and TLS: what the source connects to (no password). */
function connectionText(source: SourceView): string | null {
  if (!source.host) return null;
  const login = source.user ? `${source.user}@` : "";
  const port = source.port ? `:${source.port}` : "";
  const databases = source.database.length ? ` · ${source.database.join(", ")}` : "";
  return `${login}${source.host}${port}${databases}${source.secure ? " · TLS" : ""}`;
}

const needsAttention = (s: SourceView) => !s.configured || s.last_run?.status === "failed";

function RunState({ run, queued }: { run: IngestRun | null; queued: boolean }) {
  const { ui } = useConfig();
  if (queued) return <StatusBadge status="queued" />;
  if (!run) return <Badge>never run</Badge>;
  return (
    <span className="flex flex-wrap items-center gap-2">
      <StatusBadge status={run.status} />
      <span className="text-xs text-muted">
        {run.status === "running" ? "started" : "finished"} {formatTime(run.finished_at ?? run.started_at, ui.defaultLocale)}
      </span>
    </span>
  );
}

function RunStats({ run }: { run: IngestRun }) {
  const { ui } = useConfig();
  const shown = RUN_STATS.filter(([key]) => typeof run.stats[key] === "number");
  if (!shown.length) return null;
  return (
    <dl
      aria-label={`Last run of ${run.source_id}`}
      className="grid grid-cols-[repeat(auto-fill,minmax(7.5rem,1fr))] gap-px overflow-hidden rounded-md border border-border bg-border"
    >
      {shown.map(([key, label]) => (
        <div key={key} className="bg-surface px-3 py-2">
          <dt className="text-xs text-muted">{label}</dt>
          <dd className="text-sm font-semibold text-fg">{formatCount(run.stats[key] as number, ui.defaultLocale)}</dd>
        </div>
      ))}
    </dl>
  );
}

function RegisterForm({ source }: { source: SourceView }) {
  const api = useApi();
  const queries = useQueryClient();
  const [name, setName] = useState(source.source_id);
  const register = useMutation({
    mutationFn: () =>
      api.postJson<SourceView>("sources", undefined, {
        source_id: source.source_id,
        display_name: name,
      }),
    onSuccess: () => queries.invalidateQueries({ queryKey: SOURCES_KEY }),
  });
  function submit(event: FormEvent) {
    event.preventDefault();
    register.mutate();
  }
  return (
    <form
      onSubmit={submit}
      aria-label={`Register ${source.source_id}`}
      className="flex flex-wrap items-end gap-3 rounded-md border border-dashed border-border-strong bg-surface-muted/50 p-3"
    >
      <Field label="Display name">
        <input className={`${controlClass} w-64`} required value={name} onChange={(e) => setName(e.target.value)} />
      </Field>
      <Button type="submit" variant="primary" disabled={register.isPending}>
        Register
      </Button>
      <p className="text-xs text-muted">Registering adds the source to the catalog so it can be ingested.</p>
      {register.isError && (
        <div className="w-full">
          <Alert>{errorText(register.error)}</Alert>
        </div>
      )}
    </form>
  );
}

function SourceCard({ source, queued, onQueued }: { source: SourceView; queued: boolean; onQueued: () => void }) {
  const api = useApi();
  const queries = useQueryClient();
  const { uiRoutes } = useConfig();
  const title = source.display_name ?? source.source_id;
  const connection = connectionText(source);
  const test = useMutation({
    mutationFn: () => api.postJson<ConnectionTest>("sources", subPath(source.source_id, "test")),
  });
  const run = useMutation({
    mutationFn: (force: boolean) =>
      api.postJson<JobTicket>("sources", subPath(source.source_id, "runs"), { force }),
    onSuccess: async (ticket) => {
      if (ticket.state === "queued") onQueued();
      await queries.invalidateQueries({ queryKey: SOURCES_KEY });
    },
  });
  const busy = queued || run.isPending || source.last_run?.status === "running";

  return (
    <article aria-label={title} className="rounded-lg border border-border bg-surface shadow-xs">
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-border px-4 py-3">
        <div className="flex min-w-0 items-start gap-3">
          <span aria-hidden className="mt-0.5 flex size-8 shrink-0 items-center justify-center rounded-md bg-accent-soft text-accent">
            <Database className="size-4" />
          </span>
          <div className="min-w-0">
            <h2 className="text-base font-semibold text-fg">{title}</h2>
            <p className="flex flex-wrap items-center gap-x-2 text-xs text-muted">
              <code>{source.source_id}</code>
              <span aria-hidden>·</span>
              <span>{source.adapter ?? "no adapter"}</span>
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2">
          {!source.configured ? (
            <Badge tone="danger" dot>
              not configured
            </Badge>
          ) : !source.registered ? (
            <Badge dot>not registered</Badge>
          ) : (
            <RunState run={source.last_run} queued={queued} />
          )}
        </div>
      </header>

      <div className="space-y-4 px-4 py-4">
        <dl className="grid gap-x-6 gap-y-3 sm:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
          <div className="min-w-0">
            <dt className="text-xs font-medium text-muted">Connection</dt>
            <dd className="truncate text-sm text-fg">{connection ? <code>{connection}</code> : "—"}</dd>
          </div>
          <div>
            <dt className="text-xs font-medium text-muted">Database role</dt>
            <dd className="text-sm text-fg">{source.db_role ? <code>{source.db_role}</code> : "—"}</dd>
          </div>
        </dl>
        {source.description && <p className="text-sm text-fg">{source.description}</p>}
        {source.last_run && <RunStats run={source.last_run} />}
        {source.last_run?.error && <Alert>Last run failed: {source.last_run.error}</Alert>}
        {source.configured && !source.registered && <RegisterForm source={source} />}
        {test.data && (
          <Alert tone={test.data.ok ? "success" : "danger"} role="status">
            {test.data.ok ? "Connected" : "Connection failed"}: {test.data.detail} ({test.data.latency_ms} ms)
          </Alert>
        )}
        {(test.isError || run.isError) && <Alert>{errorText(test.error ?? run.error)}</Alert>}
      </div>

      {source.configured && (
        <footer className="flex flex-wrap items-center justify-end gap-2 border-t border-border bg-surface-muted/40 px-4 py-2.5">
          <Button icon={PlugZap} onClick={() => test.mutate()} disabled={test.isPending}>
            Test connection
          </Button>
          {source.registered && (
            <>
              <Link
                className={buttonClass("secondary")}
                to={{ pathname: uiRoutes.catalog, search: new URLSearchParams({ source: source.source_id }).toString() }}
              >
                <FolderSearch aria-hidden className="size-4" />
                Browse catalog
              </Link>
              <Button icon={RotateCcw} onClick={() => run.mutate(true)} disabled={busy}>
                Re-run all objects
              </Button>
              <Button variant="primary" icon={Play} onClick={() => run.mutate(false)} disabled={busy}>
                Run ingestion
              </Button>
            </>
          )}
        </footer>
      )}
    </article>
  );
}

/**
 * Sources from settings: register them, test their connection, start ingestion runs and
 * follow them. While a run is queued or running the list refreshes every poll interval.
 */
export function SourcesPage() {
  const api = useApi();
  const { ui } = useConfig();
  const [search, setSearch] = useState("");
  const [show, setShow] = useState<Show>("all");
  /**
   * Source id -> the run id that was latest when a job was queued. The job counts as queued
   * until the source reports a different (newer) run.
   */
  const [queued, setQueued] = useState<Record<string, string | null>>({});
  const stillQueued = (s: SourceView) =>
    s.source_id in queued && (s.last_run?.run_id ?? null) === queued[s.source_id];
  const sources = useQuery({
    queryKey: SOURCES_KEY,
    queryFn: () => api.getJson<SourceView[]>("sources"),
    refetchInterval: (query) => {
      const data = query.state.data ?? [];
      const active = data.some((s) => s.last_run?.status === "running" || stillQueued(s));
      return active ? ui.pollIntervalMs : false;
    },
  });
  const data = useMemo(() => sources.data ?? [], [sources.data]);
  const counts = {
    all: data.length,
    registered: data.filter((s) => s.registered).length,
    unregistered: data.filter((s) => s.configured && !s.registered).length,
    attention: data.filter(needsAttention).length,
  };
  const running = data.filter((s) => s.last_run?.status === "running" || stillQueued(s)).length;
  const needle = search.trim().toLowerCase();
  const shown = data.filter((s) => {
    const matches =
      !needle ||
      [s.source_id, s.display_name ?? "", s.host ?? "", s.adapter ?? ""].some((v) => v.toLowerCase().includes(needle));
    const inView =
      show === "all" ||
      (show === "registered" && s.registered) ||
      (show === "unregistered" && s.configured && !s.registered) ||
      (show === "attention" && needsAttention(s));
    return matches && inView;
  });

  return (
    <section className="space-y-6">
      <PageHeader
        title="Sources"
        description="Databases configured in the environment. Register one to add it to the catalog, then ingest it to profile, group and describe its objects."
        actions={
          <Button icon={RefreshCw} onClick={() => void sources.refetch()} disabled={sources.isFetching}>
            Refresh
          </Button>
        }
      />
      {sources.isSuccess && data.length > 0 && (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <StatTile label="Configured" value={formatCount(counts.all, ui.defaultLocale)} />
          <StatTile label="Registered" value={formatCount(counts.registered, ui.defaultLocale)} tone="success" />
          <StatTile label="Running or queued" value={formatCount(running, ui.defaultLocale)} tone="accent" />
          <StatTile
            label="Need attention"
            value={formatCount(counts.attention, ui.defaultLocale)}
            tone={counts.attention ? "danger" : "neutral"}
            hint="Not configured, or the last run failed"
          />
        </div>
      )}
      {sources.isSuccess && data.length > 0 && (
        <Toolbar>
          <SearchInput
            label="Search sources"
            value={search}
            onChange={setSearch}
            placeholder="Name, id, host or adapter"
            className="w-72"
          />
          <Segmented<Show>
            label="Show"
            value={show}
            onChange={setShow}
            options={[
              { value: "all", label: "All", count: counts.all },
              { value: "registered", label: "Registered", count: counts.registered },
              { value: "unregistered", label: "Not registered", count: counts.unregistered },
              { value: "attention", label: "Needs attention", count: counts.attention },
            ]}
          />
        </Toolbar>
      )}
      {sources.isPending && <Loading>Loading sources…</Loading>}
      {sources.isError && <Alert>{errorText(sources.error)}</Alert>}
      {sources.isSuccess && data.length === 0 && (
        <Card>
          <EmptyState icon={Database} title="No sources are configured">
            Add <code>SOURCE_IDS</code> and its <code>SOURCE__&lt;ID&gt;__*</code> keys to the environment.
          </EmptyState>
        </Card>
      )}
      {sources.isSuccess && data.length > 0 && shown.length === 0 && (
        <Card>
          <EmptyState icon={FolderSearch} title="No source matches">
            Clear the search or choose another filter.
          </EmptyState>
        </Card>
      )}
      <div className="space-y-4">
        {shown.map((source) => (
          <SourceCard
            key={source.source_id}
            source={source}
            queued={stillQueued(source)}
            onQueued={() =>
              setQueued((current) => ({ ...current, [source.source_id]: source.last_run?.run_id ?? null }))
            }
          />
        ))}
      </div>
    </section>
  );
}
