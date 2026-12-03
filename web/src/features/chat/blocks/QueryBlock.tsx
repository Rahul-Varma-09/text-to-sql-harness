import { Check, Code2, Copy } from "lucide-react";
import { useEffect, useState } from "react";

import { Badge, Button, KeyValues, Tabs } from "../../../ui";
import type { QueryIR, ShownQuery } from "../types";
import type { BlockProps } from "./registry";

export interface QueryData {
  readonly ir: QueryIR;
  readonly via: "generated" | "merged";
  readonly changes: readonly string[];
  /** Null until the rows arrive, or when the question never reached the database. */
  readonly query: ShownQuery | null;
}

type View = "sql" | "semantic";

/** Member names wrap and read as code; KeyValues would cut them off. */
function list(items: readonly string[]) {
  if (!items.length) return "—";
  return <span className="whitespace-normal break-all font-mono text-xs">{items.join(", ")}</span>;
}

function value(v: unknown): string {
  if (v === null || v === undefined) return "(no value)";
  if (typeof v === "string" || typeof v === "number" || typeof v === "boolean") return String(v);
  return JSON.stringify(v);
}

function period(p: Record<string, unknown>): string {
  return Object.entries(p)
    .map(([key, v]) => `${key} ${value(v)}`)
    .join(", ");
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 2000);
    return () => clearTimeout(timer);
  }, [copied]);
  return (
    <Button
      size="sm"
      variant="ghost"
      aria-label={copied ? "Copied" : "Copy the SQL"}
      onClick={() => {
        void navigator.clipboard?.writeText(text).then(() => setCopied(true));
      }}
    >
      {copied ? <Check aria-hidden className="size-3.5 text-success" /> : <Copy aria-hidden className="size-3.5" />}
      {copied ? "Copied" : "Copy"}
    </Button>
  );
}

/** "Show query": the SQL that ran and the semantic query it came from. */
export function QueryBlock({ data }: BlockProps<QueryData>) {
  const [chosen, setView] = useState<View>("sql");
  const { ir, query } = data;
  // The SQL arrives with the rows, after this block first shows; until then only the
  // semantic query exists.
  const view: View = query ? chosen : "semantic";
  const time = ir.time
    ? `${ir.time.dimension}: ${period(ir.time.period)}${ir.time.granularity ? `, by ${ir.time.granularity}` : ""}`
    : "all dates";
  return (
    <details className="rounded-md border border-border">
      <summary className="flex cursor-pointer select-none items-center gap-2 px-3 py-2 text-xs font-medium text-muted hover:text-fg">
        <Code2 aria-hidden className="size-3.5" /> Show query
      </summary>
      <div className="space-y-3 border-t border-border p-3">
        <Tabs<View>
          label="Query views"
          value={view}
          onChange={setView}
          tabs={[
            ...(query ? [{ value: "sql" as const, label: "SQL" }] : []),
            { value: "semantic", label: "Semantic query" },
          ]}
        />
        {view === "sql" && query ? (
          <div className="space-y-2" role="tabpanel" aria-label="SQL">
            <div className="flex items-center gap-2">
              <Badge>{query.dialect}</Badge>
              <span className="text-xs text-muted">source {query.source_id}</span>
              <span className="ml-auto">
                <CopyButton text={query.statement} />
              </span>
            </div>
            <pre className="max-h-80 overflow-auto rounded-md bg-surface-muted p-3 font-mono text-xs leading-relaxed text-fg">
              <code>{query.statement}</code>
            </pre>
          </div>
        ) : (
          <div className="space-y-3" role="tabpanel" aria-label="Semantic query">
            {data.via === "merged" && (
              <p className="text-xs text-muted">
                Built from your previous question{data.changes.length ? `: ${data.changes.join("; ")}` : "."}
              </p>
            )}
            <KeyValues
              items={[
                ["Metrics", list(ir.metrics)],
                ["Grouped by", list(ir.dimensions)],
                ["Time", <span className="whitespace-normal">{time}</span>],
                ["Filters", list(ir.filters.map((f) => `${f.member} ${f.op} ${f.values.map(value).join(", ")}`.trim()))],
                ["Order", list(ir.order_by.map((o) => `${o.member} ${o.direction}`))],
                ["Limit", ir.limit === null ? "default" : String(ir.limit)],
              ]}
            />
          </div>
        )}
      </div>
    </details>
  );
}
