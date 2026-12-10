import {
  API_ROUTES,
  FEATURES,
  UI_PAGES,
  type Feature,
  type RuntimeConfig,
} from "./types";

export class ConfigError extends Error {
  override name = "ConfigError";
}

type Json = Record<string, unknown>;

const isObject = (value: unknown): value is Json =>
  typeof value === "object" && value !== null && !Array.isArray(value);

/** Validates the shape the backend serves; every problem is listed, none is silently fixed. */
export function parseRuntimeConfig(raw: unknown): RuntimeConfig {
  const problems: string[] = [];
  const section = (name: string): Json => {
    const value = isObject(raw) ? raw[name] : undefined;
    if (!isObject(value)) problems.push(`${name}: missing or not an object`);
    return isObject(value) ? value : {};
  };
  const str = (obj: Json, path: string, key: string) => {
    if (typeof obj[key] !== "string" || obj[key] === "") problems.push(`${path}.${key}: expected text`);
  };
  const num = (obj: Json, path: string, key: string) => {
    if (typeof obj[key] !== "number" || !Number.isFinite(obj[key])) {
      problems.push(`${path}.${key}: expected a number`);
    }
  };
  const oneOf = (obj: Json, path: string, key: string, allowed: readonly string[]) => {
    if (!allowed.includes(obj[key] as string)) {
      problems.push(`${path}.${key}: expected one of ${allowed.join(", ")}`);
    }
  };

  const app = section("app");
  str(app, "app", "name");
  oneOf(app, "app", "env", ["dev", "staging", "prod"]);

  const api = section("api");
  for (const key of ["basePath", "version", "prefix"]) str(api, "api", key);

  const routes = section("routes");
  for (const key of API_ROUTES) str(routes, "routes", key);

  const uiRoutes = section("uiRoutes");
  for (const key of UI_PAGES) str(uiRoutes, "uiRoutes", key);

  const ui = section("ui");
  if (typeof ui.appTagline !== "string") problems.push("ui.appTagline: expected text (may be empty)");
  for (const key of ["appTitle", "theme", "defaultLocale", "currency"]) str(ui, "ui", key);
  for (const key of ["pollIntervalMs", "progressPollMs", "pageSize", "tableVirtualizeAfter"]) num(ui, "ui", key);
  oneOf(ui, "ui", "streamTransport", ["sse", "websocket"]);
  oneOf(ui, "ui", "chartRenderer", ["chartjs", "uplot"]);
  const features = Array.isArray(ui.features) ? ui.features : null;
  if (!features) problems.push("ui.features: expected a list");
  const unknown = (features ?? []).filter((f) => !FEATURES.includes(f as Feature));
  if (unknown.length) problems.push(`ui.features: unknown feature(s) ${unknown.join(", ")}`);

  const auth = section("auth");
  for (const key of ["accessTtlS", "refreshTtlS", "passwordMinLength"]) num(auth, "auth", key);

  if (problems.length) {
    throw new ConfigError(`Invalid runtime config:\n  ${problems.join("\n  ")}`);
  }
  return raw as unknown as RuntimeConfig;
}

/** Fetches and validates the runtime config before the app renders. */
export async function loadRuntimeConfig(
  url: string = import.meta.env.VITE_RUNTIME_CONFIG_URL,
  fetchFn: typeof fetch = fetch,
): Promise<RuntimeConfig> {
  if (!url) throw new ConfigError("VITE_RUNTIME_CONFIG_URL is not set");
  let response: Response;
  try {
    response = await fetchFn(new URL(url, window.location.href));
  } catch (error) {
    throw new ConfigError(`Could not reach the runtime config at ${url}: ${String(error)}`);
  }
  if (!response.ok) {
    throw new ConfigError(`Runtime config at ${url} answered HTTP ${response.status}`);
  }
  return parseRuntimeConfig(await response.json());
}
