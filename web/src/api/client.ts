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
   * POST ``body`` and return the response unread, for a streamed answer: same token and 401
   * renewal as ``request``; a non-2xx response throws ``ApiError`` with the server's body.
   */
  stream(route: ApiRoute, path: string | undefined, body: unknown, signal?: AbortSignal): Promise<Response>;
  getJson<T>(route: ApiRoute, path?: string): Promise<T>;
  postJson<T>(route: ApiRoute, path?: string, body?: unknown): Promise<T>;
  putJson<T>(route: ApiRoute, path?: string, body?: unknown): Promise<T>;
  patchJson<T>(route: ApiRoute, path?: string, body?: unknown): Promise<T>;
}

export interface ApiClientOptions {
  fetch?: typeof fetch;
  /** Current access token, sent as a bearer token when present. */
  getToken?: () => string | null;
  /**
   * Called once when a request gets 401, with the token that request carried. Resolve true
   * when a newer access token is available (the request is then retried once), false to
   * give up and surface the 401.
   */
  onUnauthorized?: (rejectedToken: string | null) => Promise<boolean>;
}

export function createApiClient(config: RuntimeConfig, options: ApiClientOptions = {}): ApiClient {
  const fetchFn = options.fetch ?? ((...args: Parameters<typeof fetch>) => fetch(...args));
  const getToken = options.getToken ?? (() => null);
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
    token: string | null,
    accept = "application/json",
    signal?: AbortSignal,
  ): Promise<Response> => {
    const headers = new Headers({ Accept: accept });
    if (token) headers.set("Authorization", `Bearer ${token}`);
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
    const token = getToken();
    let response = await send(method, target, body, token);
    if (response.status === 401 && onUnauthorized && (await onUnauthorized(token))) {
      response = await send(method, target, body, getToken());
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
    const token = getToken();
    let response = await send("POST", target, body, token, accept, signal);
    if (response.status === 401 && onUnauthorized && (await onUnauthorized(token))) {
      response = await send("POST", target, body, getToken(), accept, signal);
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
