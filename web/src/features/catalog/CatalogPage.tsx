import { useQuery } from "@tanstack/react-query";
import { ArrowRight, Database, FileSearch, Table2 } from "lucide-react";
import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import { Alert, Badge, Card, EmptyState, errorText, formatCount, formatPercent, formatTime, KeyValues, Loading, Meter, PageHeader, ScrollRegion, SearchInput, Select, StatTile, StatusBadge, subPath, table, Tabs, Toolbar, type Tone } from "../../ui";
import { SOURCES_KEY, type SourceView } from "../sources/api";
import {
  qualified,
  type ArtifactStatus,
  type ColumnView,
  type ObjectDetail,
  type ObjectSummary,
  type RelationshipView,
} from "./api";

const SOURCE_PARAM = "source";
const OBJECT_PARAM = "object";
const TOP_VALUES_SHOWN = 3;
const ALL = "";
const UNGROUPED = "__none";

const KIND_LABEL: Record<ObjectSummary["kind"], string> = {
  table: "table",
  view: "view",
  materialized_view: "materialized view",
  collection: "collection",
};

type ObjectSort = "name" | "rows" | "columns";

/** Badge colour per column group: keys and bookkeeping muted, business meaning coloured. */
const GROUP_TONE: Record<string, Tone> = {
  id: "neutral",
  audit: "neutral",
  money: "success",
  measure: "success",
  status: "warning",
  datetime: "accent",
  attribute: "accent",
  text: "neutral",
};

/** The artifact's trust tier or a reviewer's decision (P2.2); nothing for a bare proposal. */
function StatusMark({ status }: { status: ArtifactStatus }) {
  if (status === "proposed") return null;
  return <StatusBadge status={status} />;
}

function ObjectList({
  objects,
  selected,
  onSelect,
}: {
  objects: ObjectSummary[];
  selected: string | null;
  onSelect: (key: string) => void;
}) {
  const { ui } = useConfig();
  const [filter, setFilter] = useState("");
  const [namespace, setNamespace] = useState(ALL);
  const [kind, setKind] = useState(ALL);
  const [sort, setSort] = useState<ObjectSort>("name");
  const namespaces = useMemo(() => [...new Set(objects.map((o) => o.namespace))].sort(), [objects]);
  const kinds = useMemo(() => [...new Set(objects.map((o) => o.kind))].sort(), [objects]);
  const shown = useMemo(() => {
    const needle = filter.trim().toLowerCase();
    const matching = objects.filter(
      (o) =>
        (!needle || qualified(o).toLowerCase().includes(needle) || o.description?.toLowerCase().includes(needle)) &&
        (namespace === ALL || o.namespace === namespace) &&
        (kind === ALL || o.kind === kind),
    );
    const by: Record<ObjectSort, (a: ObjectSummary, b: ObjectSummary) => number> = {
      name: (a, b) => a.name.localeCompare(b.name),
      rows: (a, b) => (b.estimated_rows ?? -1) - (a.estimated_rows ?? -1),
      columns: (a, b) => b.columns - a.columns,
    };
    return [...matching].sort(by[sort]);
  }, [objects, filter, namespace, kind, sort]);
  const groups = [...new Set(shown.map((o) => o.namespace))].sort();

  return (
    <nav aria-label="Objects" className="flex min-h-0 flex-col">
      <div className="space-y-3 border-b border-border p-3">
        <SearchInput label="Find an object" value={filter} onChange={setFilter} placeholder="Name or description" />
        <div className="grid grid-cols-2 gap-2">
          <Select
            label="Database"
            value={namespace}
            onChange={setNamespace}
            options={[{ value: ALL, label: "All databases" }, ...namespaces.map((n) => ({ value: n, label: n }))]}
          />
          <Select
            label="Kind"
            value={kind}
            onChange={setKind}
            options={[{ value: ALL, label: "All kinds" }, ...kinds.map((k) => ({ value: k, label: KIND_LABEL[k] }))]}
          />
        </div>
        <div className="flex items-center justify-between gap-2">
          <p className="text-xs text-muted">
            {shown.length} of {objects.length} objects
          </p>
          <Select
            inline
            label="Sort"
            value={sort}
            onChange={(v) => setSort(v as ObjectSort)}
            options={[
              { value: "name", label: "Name" },
              { value: "rows", label: "Rows" },
              { value: "columns", label: "Columns" },
            ]}
            className="w-40"
          />
        </div>
      </div>
      <div className="max-h-[calc(100vh-22rem)] min-h-64 space-y-3 overflow-y-auto p-2">
        {groups.map((group) => (
          <div key={group} className="space-y-0.5">
            <h2 className="px-2 pt-1 text-[0.6875rem] font-semibold tracking-wider text-subtle uppercase">{group}</h2>
            <ul className="space-y-0.5">
              {shown
                .filter((o) => o.namespace === group)
                .map((o) => {
                  const key = qualified(o);
                  const active = selected === key;
                  return (
                    <li key={key}>
                      <button
                        type="button"
                        onClick={() => onSelect(key)}
                        aria-current={active ? "true" : undefined}
                        className={`w-full rounded-md px-2 py-1.5 text-left ${
                          active ? "bg-accent-soft ring-1 ring-accent/30" : "hover:bg-surface-muted"
                        }`}
                      >
                        <span className={`block truncate font-mono text-xs ${active ? "text-accent" : "text-fg"}`}>
                          {o.name}
                        </span>
                        <span className="block text-xs text-muted">
                          {KIND_LABEL[o.kind]} · {o.columns} columns · {o.grouped_columns} grouped
                          {o.estimated_rows !== null && <> · {formatCount(o.estimated_rows, ui.defaultLocale)} rows</>}
                        </span>
                      </button>
                    </li>
                  );
                })}
            </ul>
          </div>
        ))}
        {shown.length === 0 && <p className="px-2 py-6 text-center text-sm text-muted">No object matches.</p>}
      </div>
    </nav>
  );
}

function ColumnRow({ column }: { column: ColumnView }) {
  const { ui } = useConfig();
  const profile = column.profile;
  const keys = [column.in_primary_key && "primary key", column.in_sort_key && "sort key"].filter(Boolean);
  return (
    <tr className={table.row}>
      <th scope="row" className={`${table.td} text-left font-normal`}>
        <span className="font-mono text-xs font-medium text-fg">{column.name}</span>
        {keys.length > 0 && <span className="block text-xs text-muted">{keys.join(", ")}</span>}
      </th>
      <td className={table.td}>
        <code className="text-xs text-muted">{column.native_type}</code>
        {column.numbers_as_text && (
          <span className="mt-1 block" title="Its values are all numbers: stored as a number, it would sort, sum and filter as one">
            <Badge tone="danger">number stored as text</Badge>
          </span>
        )}
      </td>
      <td className={table.td}>
        {column.group ? (
          <span className="flex flex-wrap items-center gap-1">
            <Badge tone={GROUP_TONE[column.group.group] ?? "neutral"}>{column.group.group}</Badge>
            <StatusMark status={column.group.status} />
            <span className="text-xs text-muted">{formatPercent(column.group.confidence, ui.defaultLocale)}</span>
          </span>
        ) : (
          <span className="text-xs text-subtle" title="No rule or LLM proposal found it to be an id, money, status, date/time or audit column">
            not grouped
          </span>
        )}
      </td>
      <td className={`${table.td} max-w-md text-fg`}>
        {column.description?.text ?? column.comment ?? ""}
        {!column.description && !column.comment && <span className="text-subtle">—</span>}
      </td>
      <td className={`${table.num} w-28`}>
        {profile ? (
          <span className="flex flex-col items-end gap-1">
            <span>{formatPercent(profile.null_fraction, ui.defaultLocale)}</span>
            <span className="w-16">
              <Meter value={profile.null_fraction} label={`${column.name} nulls`} tone="neutral" />
            </span>
          </span>
        ) : (
          <span className="text-subtle">—</span>
        )}
      </td>
      <td className={table.num}>{formatCount(profile?.distinct_estimate, ui.defaultLocale)}</td>
      <td className={`${table.td} text-xs text-muted`}>
        {profile?.top_values
          .slice(0, TOP_VALUES_SHOWN)
          .map(([value, count]) => `${String(value)} (${formatCount(count, ui.defaultLocale)})`)
          .join(", ")}
      </td>
    </tr>
  );
}

function ColumnsTable({ columns }: { columns: ColumnView[] }) {
  const [search, setSearch] = useState("");
  const [group, setGroup] = useState(ALL);
  const groups = [...new Set(columns.flatMap((c) => (c.group ? [c.group.group] : [])))].sort();
  const needle = search.trim().toLowerCase();
  const shown = columns.filter(
    (c) =>
      (!needle ||
        c.name.toLowerCase().includes(needle) ||
        (c.description?.text ?? c.comment).toLowerCase().includes(needle)) &&
      (group === ALL || (group === UNGROUPED ? !c.group : c.group?.group === group)),
  );
  return (
    <div className="space-y-3">
      <div role="group" aria-label="Column filters" className="flex flex-wrap items-end gap-3">
        <SearchInput label="Find a column" value={search} onChange={setSearch} placeholder="Name or description" className="w-64" />
        <Select
          label="Group"
          value={group}
          onChange={setGroup}
          options={[
            { value: ALL, label: "All groups" },
            ...groups.map((g) => ({ value: g, label: g })),
            { value: UNGROUPED, label: "Not grouped" },
          ]}
        />
        <span className="pb-1.5 text-xs text-muted">
          {shown.length} of {columns.length} columns
        </span>
      </div>
      <ScrollRegion label="Columns table" className="rounded-md border border-border">
        <table aria-label="Columns" className={table.table}>
          <thead className={table.head}>
            <tr>
              <th className={table.th}>Column</th>
              <th className={table.th}>Type</th>
              <th className={table.th}>Group</th>
              <th className={table.th}>Description</th>
              <th className={`${table.th} text-right`}>Nulls</th>
              <th className={`${table.th} text-right`}>Distinct</th>
              <th className={table.th}>Most frequent</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((column) => (
              <ColumnRow key={column.name} column={column} />
            ))}
          </tbody>
        </table>
        {shown.length === 0 && <p className="px-3 py-6 text-center text-sm text-muted">No column matches.</p>}
      </ScrollRegion>
    </div>
  );
}

function Joins({
  title,
  joins,
  other,
  onSelect,
}: {
  title: string;
  joins: RelationshipView[];
  other: (join: RelationshipView) => string;
  onSelect: (key: string) => void;
}) {
  const { ui } = useConfig();
  return (
    <section aria-label={title} className="space-y-2">
      <h3 className="text-sm font-semibold text-fg">
        {title} <span className="font-normal text-muted">({joins.length})</span>
      </h3>
      {joins.length === 0 ? (
        <p className="rounded-md border border-dashed border-border px-3 py-4 text-sm text-muted">None inferred.</p>
      ) : (
        <ScrollRegion label="Joins table" className="rounded-md border border-border">
          <table className={table.table}>
            <thead className={table.head}>
              <tr>
                <th className={table.th}>Join</th>
                <th className={table.th}>Other object</th>
                <th className={table.th}>Cardinality</th>
                <th className={table.th}>Status</th>
                <th className={`${table.th} text-right`}>Confidence</th>
                <th className={table.th}>Evidence</th>
              </tr>
            </thead>
            <tbody>
              {joins.map((join) => (
                <tr key={join.subject} className={table.row}>
                  <td className={table.td}>
                    <code className="text-xs text-fg">{join.join}</code>
                  </td>
                  <td className={table.td}>
                    <button
                      type="button"
                      className="inline-flex items-center gap-1 font-mono text-xs text-accent hover:underline"
                      onClick={() => onSelect(other(join))}
                    >
                      {other(join)}
                      <ArrowRight aria-hidden className="size-3" />
                    </button>
                  </td>
                  <td className={table.td}>
                    <Badge>{join.cardinality.replaceAll("_", " ")}</Badge>
                  </td>
                  <td className={table.td}>
                    <StatusMark status={join.status} />
                  </td>
                  <td className={table.num}>{formatPercent(join.confidence, ui.defaultLocale)}</td>
                  <td className={`${table.td} text-xs text-muted`}>
                    evidence: {join.evidence.map((e) => e.kind.replaceAll("_", " ")).join(", ") || "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </ScrollRegion>
      )}
    </section>
  );
}

type PanelTab = "columns" | "joins";

function ObjectPanel({ sourceId, objectKey, onSelect }: { sourceId: string; objectKey: string; onSelect: (key: string) => void }) {
  const api = useApi();
  const { ui } = useConfig();
  const [tab, setTab] = useState<PanelTab>("columns");
  const [namespace, ...rest] = objectKey.split(".");
  const name = rest.join(".");
  const detail = useQuery({
    queryKey: ["catalog", sourceId, "object", objectKey],
    queryFn: () => api.getJson<ObjectDetail>("sources", subPath(sourceId, "objects", namespace ?? "", name)),
  });
  if (detail.isPending) return <Loading>Loading {objectKey}…</Loading>;
  if (detail.isError) return <Alert>{errorText(detail.error)}</Alert>;
  const o = detail.data;
  const joins = o.outgoing.length + o.incoming.length;
  return (
    <article aria-label={objectKey} className="rounded-lg border border-border bg-surface shadow-xs">
      <header className="space-y-3 border-b border-border px-5 py-4">
        <div className="flex flex-wrap items-center gap-2">
          <Table2 aria-hidden className="size-4 text-muted" />
          <h2 className="font-mono text-lg font-semibold text-fg">{o.name}</h2>
          <Badge>{o.namespace}</Badge>
          <Badge tone="accent">{KIND_LABEL[o.kind]}</Badge>
          {o.removed && <Badge tone="danger">removed from the source</Badge>}
        </div>
        {o.description && <p className="max-w-3xl text-sm text-fg">{o.description}</p>}
        {o.comment && <p className="text-sm text-muted">{o.comment}</p>}
        <KeyValues
          items={[
            ["Rows", formatCount(o.estimated_rows, ui.defaultLocale)],
            ["Columns", `${o.columns} (${o.grouped_columns} grouped, ${o.described_columns} described)`],
            ["Primary key", o.primary_key.join(", ") || "—"],
            ["Sort key", o.sort_key.join(", ") || "—"],
            ["Partition", o.partition_key.join(", ") || "—"],
            ["Profiled", formatTime(o.profiled_at, ui.defaultLocale)],
          ]}
        />
      </header>
      <div className="space-y-4 px-5 pt-3 pb-5">
        <Tabs<PanelTab>
          label="Object details"
          value={tab}
          onChange={setTab}
          tabs={[
            { value: "columns", label: "Columns", count: o.column_views.length },
            { value: "joins", label: "Joins", count: joins },
          ]}
        />
        {tab === "columns" ? (
          <ColumnsTable columns={o.column_views} />
        ) : (
          <div className="space-y-5">
            <Joins title="Joins to other objects" joins={o.outgoing} other={(j) => j.to_object} onSelect={onSelect} />
            <Joins title="Joins from other objects" joins={o.incoming} other={(j) => j.from_object} onSelect={onSelect} />
          </div>
        )}
      </div>
    </article>
  );
}

function CatalogStats({ objects }: { objects: ObjectSummary[] }) {
  const { ui } = useConfig();
  const live = objects.filter((o) => !o.removed);
  const columns = live.reduce((n, o) => n + o.columns, 0);
  const grouped = live.reduce((n, o) => n + o.grouped_columns, 0);
  const described = live.reduce((n, o) => n + o.described_columns, 0);
  const share = (part: number) => (columns ? part / columns : null);
  return (
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
      <StatTile label="Objects" value={formatCount(live.length, ui.defaultLocale)} hint={`${live.filter((o) => o.kind === "table").length} tables`} />
      <StatTile label="Columns" value={formatCount(columns, ui.defaultLocale)} />
      <StatTile label="Grouped columns" value={formatPercent(share(grouped), ui.defaultLocale)} hint={`${formatCount(grouped, ui.defaultLocale)} of ${formatCount(columns, ui.defaultLocale)}`} tone="accent" />
      <StatTile label="Described columns" value={formatPercent(share(described), ui.defaultLocale)} hint={`${formatCount(described, ui.defaultLocale)} of ${formatCount(columns, ui.defaultLocale)}`} tone="success" />
    </div>
  );
}

/**
 * The catalog ingestion built: each registered source's objects, their columns with profiles,
 * the groups and descriptions proposed for them, and the joins inferred between them.
 */
export function CatalogPage() {
  const api = useApi();
  const { uiRoutes } = useConfig();
  const [params, setParams] = useSearchParams();
  const sources = useQuery({ queryKey: SOURCES_KEY, queryFn: () => api.getJson<SourceView[]>("sources") });
  const registered = (sources.data ?? []).filter((s) => s.registered);
  const sourceId = params.get(SOURCE_PARAM) ?? registered[0]?.source_id ?? null;
  const objectKey = params.get(OBJECT_PARAM);
  const objects = useQuery({
    queryKey: ["catalog", sourceId, "objects"],
    queryFn: () => api.getJson<ObjectSummary[]>("sources", subPath(sourceId ?? "", "objects")),
    enabled: sourceId !== null,
  });

  const select = (next: { source?: string; object?: string | null }) => {
    const search = new URLSearchParams();
    const source = next.source ?? sourceId;
    if (source) search.set(SOURCE_PARAM, source);
    const object = next.object === undefined ? objectKey : next.object;
    if (object) search.set(OBJECT_PARAM, object);
    setParams(search);
  };

  return (
    <section className="space-y-6">
      <PageHeader
        title="Catalog"
        description="Objects ingestion found in each source: their columns and profiles, the groups and descriptions proposed for them, and the joins inferred between them."
      />
      {registered.length > 0 && (
        <Toolbar>
          <Select
            label="Source"
            value={sourceId ?? ""}
            onChange={(value) => select({ source: value, object: null })}
            options={registered.map((s) => ({ value: s.source_id, label: s.display_name ?? s.source_id }))}
            className="w-64"
          />
        </Toolbar>
      )}
      {sources.isPending && <Loading>Loading sources…</Loading>}
      {(sources.isError || objects.isError) && <Alert>{errorText(sources.error ?? objects.error)}</Alert>}
      {sources.isSuccess && registered.length === 0 && (
        <Card>
          <EmptyState icon={Database} title="No source is registered yet">
            Register and ingest one on the{" "}
            <Link className="font-medium text-accent hover:underline" to={uiRoutes.sources}>
              Sources
            </Link>{" "}
            page.
          </EmptyState>
        </Card>
      )}
      {objects.isSuccess && sourceId && objects.data.length === 0 && (
        <Card>
          <EmptyState icon={FileSearch} title={`Nothing ingested yet for ${sourceId}`}>
            Run ingestion on the Sources page.
          </EmptyState>
        </Card>
      )}
      {objects.isSuccess && sourceId && objects.data.length > 0 && (
        <>
          <CatalogStats objects={objects.data} />
          <div className="grid items-start gap-6 lg:grid-cols-[20rem_minmax(0,1fr)]">
            <div className="overflow-hidden rounded-lg border border-border bg-surface shadow-xs lg:sticky lg:top-20">
              <ObjectList objects={objects.data} selected={objectKey} onSelect={(key) => select({ object: key })} />
            </div>
            <div className="min-w-0">
              {objectKey ? (
                <ObjectPanel
                  key={objectKey}
                  sourceId={sourceId}
                  objectKey={objectKey}
                  onSelect={(key) => select({ object: key })}
                />
              ) : (
                <Card>
                  <EmptyState icon={Table2} title="Pick an object">
                    Pick an object to see its columns, groups and joins.
                  </EmptyState>
                </Card>
              )}
            </div>
          </div>
        </>
      )}
    </section>
  );
}
