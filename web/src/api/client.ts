import type { ApiRoute, RuntimeConfig } from "../config";

export class ApiError extends Error {
  override name = "ApiError";
  constructor(
    readonly status: number,
    readonly url: string,
    readonly body: unknown,
  ) {
    super(`HTTP ${status} from ${url}`);
  }

  /** The server's `detail` message, when it sent one. */
  get detail(): string | null {
    const body = this.body as { detail?: unknown } | null;
    return typeof body?.detail === "string" ? body.detail : null;
  }
}

type Method = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

export interface ApiClient {
  /** `prefix + routes[route] (+ /path)`: the only way to build an API URL. */
  url(route: ApiRoute, path?: string): string;
  request<T>(method: Method, route: ApiRoute, path?: string, body?: unknown): Promise<T>;
  /**
   * POST ``body`` and return the response unread, for a streamed answer: same session and
   * 401 handling as ``request``; a non-2xx response throws ``ApiError`` with the server's body.
   */
  stream(route: ApiRoute, path: string | undefined, body: unknown, signal?: AbortSignal): Promise<Response>;
  getJson<T>(route: ApiRoute, path?: string): Promise<T>;
  postJson<T>(route: ApiRoute, path?: string, body?: unknown): Promise<T>;
  putJson<T>(route: ApiRoute, path?: string, body?: unknown): Promise<T>;
  patchJson<T>(route: ApiRoute, path?: string, body?: unknown): Promise<T>;
}

export interface ApiClientOptions {
  fetch?: typeof fetch;
  /**
   * Called once when a request gets 401 (the session cookie is missing or the session
   * ended). Resolve true to retry the request once, false to surface the 401.
   */
  onUnauthorized?: () => Promise<boolean>;
}

export function createApiClient(config: RuntimeConfig, options: ApiClientOptions = {}): ApiClient {
  const fetchFn = options.fetch ?? ((...args: Parameters<typeof fetch>) => fetch(...args));
  const onUnauthorized = options.onUnauthorized;

  const url = (route: ApiRoute, path?: string) => {
    const base = `${config.api.prefix}${config.routes[route]}`;
    if (!path) return base;
    // a query string attaches to the route itself (``?limit=50``), a sub-path after one slash
    return path.startsWith("/") || path.startsWith("?") ? `${base}${path}` : `${base}/${path}`;
  };

  const send = async (
    method: Method,
    target: string,
    body: unknown,
    accept = "application/json",
    signal?: AbortSignal,
  ): Promise<Response> => {
    const headers = new Headers({ Accept: accept });
    const init: RequestInit = { method, headers, credentials: "same-origin" };
    if (signal) init.signal = signal;
    if (body !== undefined) {
      headers.set("Content-Type", "application/json");
      init.body = JSON.stringify(body);
    }
    return fetchFn(new URL(target, window.location.href), init);
  };

  async function request<T>(method: Method, route: ApiRoute, path?: string, body?: unknown): Promise<T> {
    const target = url(route, path);
    let response = await send(method, target, body);
    if (response.status === 401 && onUnauthorized && (await onUnauthorized())) {
      response = await send(method, target, body);
    }
    if (response.status === 204) return null as T;
    const payload: unknown = await response.json().catch(() => null);
    if (!response.ok) throw new ApiError(response.status, target, payload);
    return payload as T;
  }

  async function stream(
    route: ApiRoute,
    path: string | undefined,
    body: unknown,
    signal?: AbortSignal,
  ): Promise<Response> {
    const target = url(route, path);
    const accept = "text/event-stream";
    let response = await send("POST", target, body, accept, signal);
    if (response.status === 401 && onUnauthorized && (await onUnauthorized())) {
      response = await send("POST", target, body, accept, signal);
    }
    if (!response.ok) {
      const payload: unknown = await response.json().catch(() => null);
      throw new ApiError(response.status, target, payload);
    }
    return response;
  }

  return {
    url,
    request,
    stream,
    getJson: (route, path) => request("GET", route, path),
    postJson: (route, path, body) => request("POST", route, path, body),
    putJson: (route, path, body) => request("PUT", route, path, body),
    patchJson: (route, path, body) => request("PATCH", route, path, body),
  };
}
