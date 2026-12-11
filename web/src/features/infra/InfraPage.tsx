/**
 * Infra: whether every component this deployment uses answers — the metadata store, each
 * source, the vector store, the cache, Cube, the LLM servers and the background workers —
 * grouped by what it does, re-checked every UI_POLL_INTERVAL_MS and on demand.
 */
import { useQuery } from "@tanstack/react-query";
import {
  Boxes,
  BrainCircuit,
  Database,
  HardDrive,
  Layers,
  RefreshCw,
  Search,
  Workflow,
  type LucideIcon,
} from "lucide-react";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import {
  Alert,
  Badge,
  Button,
  cx,
  errorText,
  formatTime,
  Loading,
  PageHeader,
  StatTile,
} from "../../ui";
import {
  INFRA_KEY,
  type ComponentKind,
  type ComponentState,
  type ComponentStatus,
  type InfraReport,
} from "./api";

interface Category {
  title: string;
  description: string;
  kinds: readonly ComponentKind[];
}

const CATEGORIES: readonly Category[] = [
  {
    title: "Data",
    description:
      "Where answers come from and where the app keeps its own records.",
    kinds: ["metadata", "source"],
  },
  {
    title: "Search and cache",
    description: "Card and value search, and the shared cache.",
    kinds: ["vectors", "cache"],
  },
  {
    title: "Semantic layer",
    description: "Compiles metric queries into SQL.",
    kinds: ["semantic"],
  },
  {
    title: "Language models",
    description: "The small and frontier tiers.",
    kinds: ["llm"],
  },
  {
    title: "Background jobs",
    description: "Ingestion, insights, forecasts and agent tasks.",
    kinds: ["jobs"],
  },
];

const ICON: Record<ComponentKind, LucideIcon> = {
  metadata: HardDrive,
  source: Database,
  vectors: Search,
  cache: Boxes,
  semantic: Layers,
  llm: BrainCircuit,
  jobs: Workflow,
};

const STATE: Record<
  ComponentState,
  { label: string; tone: "success" | "danger" | "neutral" | "accent" }
> = {
  up: { label: "Connected", tone: "success" },
  down: { label: "Unreachable", tone: "danger" },
  not_configured: { label: "Not configured", tone: "neutral" },
  not_probed: { label: "Not probed", tone: "accent" },
};

function ComponentCard({ component }: { component: ComponentStatus }) {
  const Icon = ICON[component.kind];
  const state = STATE[component.state];
  const failing = component.state === "down";
  return (
    <article
      aria-label={component.name}
      className={cx(
        "flex flex-col gap-3 rounded-xl border bg-surface p-4 shadow-sm",
        failing
          ? component.required
            ? "border-danger/60 ring-1 ring-danger/20"
            : "border-danger/40"
          : "border-border",
      )}
    >
      <header className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <span
            aria-hidden
            className="grid size-9 shrink-0 place-items-center rounded-lg bg-surface-muted text-muted"
          >
            <Icon className="size-[18px]" />
          </span>
          <div className="min-w-0">
            <h3 className="truncate text-sm font-semibold text-fg">
              {component.name}
            </h3>
            <p className="truncate font-mono text-xs text-subtle">
              {component.target ?? "—"}
            </p>
          </div>
        </div>
        <Badge tone={state.tone} dot>
          {state.label}
        </Badge>
      </header>
      <p
        className={cx(
          "text-sm break-words",
          failing ? "text-danger" : "text-muted",
        )}
      >
        {component.detail || "—"}
      </p>
      <footer className="mt-auto flex items-center justify-between text-xs text-subtle">
        <span>{component.required ? "Required" : "Optional"}</span>
        {component.latency_ms !== null && (
          <span data-numeric>{component.latency_ms} ms</span>
        )}
      </footer>
    </article>
  );
}

function Summary({ components }: { components: ComponentStatus[] }) {
  const count = (state: ComponentState) =>
    components.filter((c) => c.state === state).length;
  const requiredDown = components.filter(
    (c) => c.required && c.state === "down",
  ).length;
  return (
    <div
      role="group"
      aria-label="Summary"
      className="grid grid-cols-2 gap-3 md:grid-cols-4"
    >
      <StatTile label="Connected" value={count("up")} tone="success" />
      <StatTile
        label="Unreachable"
        value={count("down")}
        tone={count("down") ? "danger" : "neutral"}
        hint={requiredDown ? `${requiredDown} required` : undefined}
      />
      <StatTile
        label="Not configured"
        value={count("not_configured")}
        tone="neutral"
      />
      <StatTile label="Not probed" value={count("not_probed")} tone="accent" />
    </div>
  );
}

export function InfraPage() {
  const api = useApi();
  const { ui } = useConfig();
  const report = useQuery({
    queryKey: INFRA_KEY,
    queryFn: () => api.getJson<InfraReport>("admin", "infra"),
    refetchInterval: ui.pollIntervalMs,
  });
  const components = report.data?.components ?? [];
  return (
    <section className="space-y-6">
      <PageHeader
        title="Infrastructure"
        description="Whether each component this deployment uses answers right now. Every check runs at once and gives up after the probe timeout."
        actions={
          <Button
            onClick={() => void report.refetch()}
            disabled={report.isFetching}
          >
            <RefreshCw
              aria-hidden
              className={cx("size-4", report.isFetching && "animate-spin")}
            />
            {report.isFetching ? "Checking…" : "Check now"}
          </Button>
        }
      >
        {report.data && (
          <p className="text-xs text-subtle">
            Last checked {formatTime(report.data.checked_at, ui.defaultLocale)}{" "}
            · timeout {report.data.timeout_s}s per check
          </p>
        )}
      </PageHeader>
      {report.isError && <Alert>{errorText(report.error)}</Alert>}
      {report.isPending && <Loading>Checking every component…</Loading>}
      {report.data && (
        <>
          <Summary components={components} />
          {CATEGORIES.map((category) => {
            const members = components.filter((c) =>
              category.kinds.includes(c.kind),
            );
            if (!members.length) return null;
            return (
              <section
                key={category.title}
                aria-label={category.title}
                className="space-y-3"
              >
                <div className="flex flex-wrap items-baseline gap-x-2">
                  <h2 className="text-base font-semibold text-fg">
                    {category.title}
                  </h2>
                  <p className="text-xs text-muted">{category.description}</p>
                </div>
                <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
                  {members.map((component) => (
                    <ComponentCard key={component.key} component={component} />
                  ))}
                </div>
              </section>
            );
          })}
        </>
      )}
    </section>
  );
}
