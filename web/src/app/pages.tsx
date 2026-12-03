import { useQuery } from "@tanstack/react-query";
import { Compass, Construction, type LucideIcon } from "lucide-react";
import { isRouteErrorResponse, useRouteError } from "react-router";

import { useApi } from "../api";
import { useConfig } from "../config";
import { Alert, Card, EmptyState, KeyValues, Loading, PageHeader, StatusBadge } from "../ui";

interface Health {
  status: string;
  app: string;
  env: string;
  version: string;
}

function Json({ value, label }: { value: unknown; label: string }) {
  return (
    // a scrolling block must take focus so a keyboard can scroll it (WCAG 2.1.1)
    <pre
      aria-label={label}
      tabIndex={0}
      className="max-h-[32rem] overflow-auto focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent rounded-md bg-surface-muted p-4 font-mono text-xs leading-relaxed text-fg"
    >
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

/** Health and runtime config: the P0 exit gate's proof that the shell boots from .env. */
export function StatusPage() {
  const api = useApi();
  const config = useConfig();
  const health = useQuery({
    queryKey: ["health"],
    queryFn: () => api.getJson<Health>("health"),
  });
  return (
    <section className="space-y-6">
      <PageHeader title="Status" description="Whether the API is reachable, and the runtime configuration this app started with." />
      <Card title="API">
        {health.isPending && <Loading>Checking…</Loading>}
        {health.isError && <Alert>API unreachable: {health.error.message}</Alert>}
        {health.isSuccess && (
          <div className="space-y-4">
            <KeyValues
              items={[
                ["Status", <StatusBadge key="s" status={health.data.status === "ok" ? "succeeded" : "failed"} label={health.data.status} />],
                ["Application", health.data.app],
                ["Environment", health.data.env],
                ["Version", <code key="v">{health.data.version}</code>],
              ]}
            />
            <Json label="API health" value={health.data} />
          </div>
        )}
      </Card>
      <Card title="Configuration" description="Served by the API from .env; components read every path and setting from it.">
        <Json label="Runtime config" value={config} />
      </Card>
    </section>
  );
}

export function Placeholder({ title, phase, icon = Construction }: { title: string; phase: string; icon?: LucideIcon }) {
  return (
    <section className="space-y-6">
      <PageHeader title={title} />
      <Card>
        <EmptyState icon={icon} title="Not built yet">
          This screen arrives in {phase}.
        </EmptyState>
      </Card>
    </section>
  );
}

export function NotFound() {
  return (
    <section className="space-y-6">
      <PageHeader title="Page not found" />
      <Card>
        <EmptyState icon={Compass} title="Nothing here">
          This page doesn&apos;t exist or isn&apos;t enabled.
        </EmptyState>
      </Card>
    </section>
  );
}

export function RouteError() {
  const error = useRouteError();
  const message = isRouteErrorResponse(error)
    ? `${error.status} ${error.statusText}`
    : error instanceof Error
      ? error.message
      : "Unknown error";
  return (
    <section role="alert" className="mx-auto max-w-2xl space-y-3 p-8">
      <h1 className="text-2xl font-semibold text-fg">Something went wrong</h1>
      <p className="text-danger">{message}</p>
    </section>
  );
}

export function ConfigErrorScreen({ message }: { message: string }) {
  return (
    <main role="alert" className="mx-auto max-w-2xl space-y-4 p-8">
      <h1 className="text-2xl font-semibold text-fg">The app could not start</h1>
      <p className="text-muted">Its runtime configuration could not be loaded.</p>
      <pre className="overflow-auto rounded-md border border-border bg-surface-muted p-4 font-mono text-xs text-danger">
        {message}
      </pre>
    </main>
  );
}
