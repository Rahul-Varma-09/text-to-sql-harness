import { ApiError, createApiClient, type ApiClient } from "../api";
import type { RuntimeConfig } from "../config";
import type { Me } from "./types";

export type Status = "loading" | "anonymous" | "authenticated";
export interface SessionState {
  readonly status: Status;
  readonly me: Me | null;
}

/**
 * The browser side of a sign-in. The session id lives only in an httpOnly cookie the page
 * never sees; the enterprise token never leaves the server. The server re-validates the
 * token itself, so there is nothing to renew here: a 401 just means the session ended.
 */
export class AuthSession {
  private started: Promise<void> | null = null;
  private checking: Promise<boolean> | null = null;
  private state: SessionState = { status: "loading", me: null };
  private readonly listeners = new Set<() => void>();
  /** Auth calls use a client without the 401 hook, so a failing check can't recurse. */
  private readonly api: ApiClient;

  constructor(config: RuntimeConfig, fetchFn?: typeof fetch) {
    this.api = createApiClient(config, fetchFn ? { fetch: fetchFn } : {});
  }

  // ---------------------------------------------------------------- React store protocol

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  getSnapshot = (): SessionState => this.state;

  private set(state: SessionState) {
    this.state = state;
    for (const listener of this.listeners) listener();
  }

  private signedOut() {
    this.set({ status: "anonymous", me: null });
  }

  /** Whether the session is still open; signs out when it isn't. One check at a time. */
  check = (): Promise<boolean> => {
    this.checking ??= (async () => {
      try {
        const me = await this.api.getJson<Me>("auth", "session");
        this.set({ status: "authenticated", me });
        return true;
      } catch (error) {
        if (error instanceof ApiError && error.status === 401) this.signedOut();
        else if (this.state.status === "loading") this.signedOut();
        return false;
      } finally {
        this.checking = null;
      }
    })();
    return this.checking;
  };

  /** A request got 401: the session ended on the server. Nothing to retry with. */
  onUnauthorized = async (): Promise<boolean> => {
    this.signedOut();
    return false;
  };

  // ---------------------------------------------------------------- lifecycle and actions

  /** Picks up a session the cookie still carries, once per session object. */
  start = (): Promise<void> => {
    this.started ??= this.check().then(() => undefined);
    return this.started;
  };

  dispose = (): void => undefined;

  login = async (userId: string, password: string): Promise<void> => {
    const me = await this.api.postJson<Me>("auth", "sessions", { userId, password });
    this.set({ status: "authenticated", me: { ...me, session_id: null } });
  };

  logout = async (): Promise<void> => {
    await this.api.request("DELETE", "auth", "session").catch(() => undefined);
    this.signedOut();
  };
}
