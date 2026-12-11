/** The runtime config served at ROUTE_CONFIG / runtime-config.json (app/runtime_config.py). */

export const FEATURES = [
  "chat",
  "sources",
  "catalog",
  "review",
  "semantic",
  "insights",
  "forecasts",
  "approvals",
  "admin",
  "evals",
  "infra",
  "configuration",
  "agents",
] as const;
export type Feature = (typeof FEATURES)[number];

export const API_ROUTES = [
  "config",
  "auth",
  "ask",
  "sessions",
  "sources",
  "review",
  "semantic",
  "insights",
  "forecasts",
  "approvals",
  "admin",
  "evals",
  "health",
  "mcp",
  "docs",
  "openapi",
] as const;
export type ApiRoute = (typeof API_ROUTES)[number];

export const UI_PAGES = ["status", "login", "account", ...FEATURES] as const;
export type UiPage = (typeof UI_PAGES)[number];

export interface RuntimeConfig {
  readonly app: { readonly name: string; readonly env: "dev" | "staging" | "prod" };
  readonly api: { readonly basePath: string; readonly version: string; readonly prefix: string };
  readonly routes: Readonly<Record<ApiRoute, string>>;
  readonly ui: {
    readonly appTitle: string;
    /** Under the title on the sign-in page and in the sidebar; empty for none. */
    readonly appTagline: string;
    readonly features: readonly Feature[];
    readonly theme: string;
    readonly defaultLocale: string;
    readonly currency: string;
    readonly streamTransport: "sse" | "websocket";
    readonly pollIntervalMs: number;
    /** How often a progress bar checks on its work (UI_PROGRESS_POLL_MS). */
    readonly progressPollMs: number;
    readonly pageSize: number;
    readonly chartRenderer: "chartjs" | "uplot";
    readonly tableVirtualizeAfter: number;
  };
  readonly uiRoutes: Readonly<Record<UiPage, string>>;
  readonly auth: {
    /** Hours between the server's re-checks of the enterprise token. */
    readonly sessionHours: number;
    /** Hours a session may sit unused before it ends. */
    readonly sessionMaxHours: number;
  };
}
