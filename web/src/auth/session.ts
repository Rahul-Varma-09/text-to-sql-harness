import { createApiClient, type ApiClient } from "../api";
import type { RuntimeConfig } from "../config";
import type { Me, TokenResponse } from "./types";

/** Renew the access token when this fraction of its lifetime has passed. */
export const RENEW_AT = 0.8;

export type Status = "loading" | "anonymous" | "authenticated";
export interface SessionState {
  readonly status: Status;
  readonly me: Me | null;
}

/**
 * The browser side of a sign-in. The access token lives only in this object's memory; the
 * refresh token lives in an httpOnly cookie the page never sees, so renewal just posts to
 * the refresh endpoint and the browser sends the cookie.
 */
export class AuthSession {
  private token: string | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private inFlight: Promise<boolean> | null = null;
  private started: Promise<void> | null = null;
  private state: SessionState = { status: "loading", me: null };
  private readonly listeners = new Set<() => void>();
  /** Auth calls use a client without renewal, so a failing refresh can't recurse. */
  private readonly api: ApiClient;

  constructor(config: RuntimeConfig, fetchFn?: typeof fetch) {
    this.api = createApiClient(config, { getToken: this.getToken, ...(fetchFn ? { fetch: fetchFn } : {}) });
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

  // ---------------------------------------------------------------- tokens

  getToken = (): string | null => this.token;

  private accept(response: TokenResponse) {
    this.token = response.access_token;
    this.clearTimer();
    this.timer = setTimeout(() => void this.renew(), response.expires_in * 1000 * RENEW_AT);
  }

  private clearTimer() {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
  }

  private signedOut() {
    this.token = null;
    this.clearTimer();
    this.set({ status: "anonymous", me: null });
  }

  /** One refresh at a time: concurrent callers share the result. Sending the same refresh
   * token twice would look like theft to the server and end the session. A caller whose
   * request was rejected with an older token than the current one just retries. */
  renew = (rejectedToken?: string | null): Promise<boolean> => {
    if (rejectedToken !== undefined && this.token !== null && this.token !== rejectedToken) {
      return Promise.resolve(true);
    }
    this.inFlight ??= (async () => {
      try {
        this.accept(await this.api.postJson<TokenResponse>("auth", "refresh"));
        return true;
      } catch {
        this.signedOut();
        return false;
      } finally {
        this.inFlight = null;
      }
    })();
    return this.inFlight;
  };

  private async loadMe() {
    const me = await this.api.getJson<Me>("auth", "me");
    this.set({ status: "authenticated", me });
  }

  // ---------------------------------------------------------------- lifecycle and actions

  /** Silent sign-in from the refresh cookie, once per session object. */
  start = (): Promise<void> => {
    this.started ??= (async () => {
      if (await this.renew()) await this.loadMe().catch(() => this.signedOut());
    })();
    return this.started;
  };

  dispose = (): void => this.clearTimer();

  login = async (email: string, password: string): Promise<void> => {
    this.accept(await this.api.postJson<TokenResponse>("auth", "login", { email, password }));
    await this.loadMe();
  };

  logout = async (): Promise<void> => {
    await this.api.postJson("auth", "logout").catch(() => undefined);
    this.signedOut();
  };

  changePassword = async (current: string, next: string): Promise<void> => {
    await this.api.postJson("auth", "password", { current_password: current, new_password: next });
    await this.loadMe();
  };
}
