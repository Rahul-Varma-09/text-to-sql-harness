import { http, HttpResponse, type HttpHandler } from "msw";

import { createApiClient } from "../api";
import type { Role, UserView } from "../auth";
import type { RuntimeConfig } from "../config";

interface FakeUser {
  view: UserView;
  password: string;
}

/**
 * An in-memory stand-in for the auth API (app/routers/auth.py), served through MSW at the
 * URLs the route config gives. Node's fetch keeps no cookies, so the refresh cookie is
 * modelled as ``sessionUser``: whoever it names can refresh.
 */
export class FakeAuthBackend {
  readonly users = new Map<string, FakeUser>();
  sessionUser: string | null = null;
  refreshCalls = 0;
  rateLimited = false;
  mappings: Partial<Record<Role, string>> = {};
  private readonly tokens = new Map<string, string>();
  private seq = 0;

  constructor(private readonly config: RuntimeConfig) {}

  addUser(email: string, password: string, roles: Role[], extra: Partial<UserView> = {}): UserView {
    const view: UserView = {
      user_id: `u-${++this.seq}`,
      email,
      display_name: email.split("@")[0] ?? email,
      roles,
      domains: roles.includes("domain_head") ? ["sales"] : [],
      is_active: true,
      must_change_password: false,
      locked_until: null,
      last_login_at: null,
      ...extra,
    };
    this.users.set(view.user_id, { view, password });
    return view;
  }

  /** Sign ``user`` in as if a refresh cookie were already set (silent sign-in). */
  signIn(user: UserView) {
    this.sessionUser = user.user_id;
  }

  /** Every access token stops working, as when they expire. */
  expireAccessTokens() {
    this.tokens.clear();
  }

  private issue(userId: string) {
    const token = `tok-${++this.seq}`;
    this.tokens.set(token, userId);
    this.sessionUser = userId;
    return HttpResponse.json({ access_token: token, token_type: "bearer", expires_in: 900 });
  }

  private caller(request: Request): FakeUser | null {
    const header = request.headers.get("authorization") ?? "";
    const userId = this.tokens.get(header.replace(/^Bearer /, ""));
    return userId ? (this.users.get(userId) ?? null) : null;
  }

  private admin(request: Request): FakeUser | HttpResponse<{ detail: string }> {
    const caller = this.caller(request);
    if (!caller) return HttpResponse.json({ detail: "invalid or expired token" }, { status: 401 });
    if (!caller.view.roles.includes("admin")) {
      return HttpResponse.json({ detail: "insufficient role" }, { status: 403 });
    }
    return caller;
  }

  private mappingsBody() {
    return { default_db_role: "harness_ro", mappings: this.mappings };
  }

  handlers(): HttpHandler[] {
    const api = createApiClient(this.config);
    const at = (path: string) => `*${api.url("auth", path)}`;
    const find = (email: string) =>
      [...this.users.values()].find((u) => u.view.email === email.toLowerCase());

    return [
      http.post(at("login"), async ({ request }) => {
        if (this.rateLimited) return HttpResponse.json({ detail: "too many" }, { status: 429 });
        const { email, password } = (await request.json()) as { email: string; password: string };
        const user = find(email);
        if (!user || user.password !== password || !user.view.is_active) {
          return HttpResponse.json({ detail: "invalid email or password" }, { status: 401 });
        }
        return this.issue(user.view.user_id);
      }),
      http.post(at("refresh"), () => {
        this.refreshCalls += 1;
        if (!this.sessionUser) return HttpResponse.json({ detail: "no session" }, { status: 401 });
        return this.issue(this.sessionUser);
      }),
      http.post(at("logout"), () => {
        this.sessionUser = null;
        return new HttpResponse(null, { status: 204 });
      }),
      http.get(at("me"), ({ request }) => {
        const user = this.caller(request);
        if (!user) return HttpResponse.json({ detail: "invalid or expired token" }, { status: 401 });
        return HttpResponse.json({ ...user.view, db_role: "harness_ro" });
      }),
      http.post(at("password"), async ({ request }) => {
        const user = this.caller(request);
        if (!user) return HttpResponse.json({ detail: "invalid or expired token" }, { status: 401 });
        const body = (await request.json()) as { current_password: string; new_password: string };
        if (body.current_password !== user.password) {
          return HttpResponse.json({ detail: "current password is wrong" }, { status: 403 });
        }
        user.password = body.new_password;
        user.view = { ...user.view, must_change_password: false };
        return new HttpResponse(null, { status: 204 });
      }),
      http.get(at("users"), ({ request }) => {
        const caller = this.admin(request);
        if (caller instanceof Response) return caller;
        const views = [...this.users.values()].map((u) => u.view);
        return HttpResponse.json(views.sort((a, b) => a.email.localeCompare(b.email)));
      }),
      http.post(at("users"), async ({ request }) => {
        const caller = this.admin(request);
        if (caller instanceof Response) return caller;
        const body = (await request.json()) as {
          email: string;
          display_name: string;
          password: string;
          roles: Role[];
          domains: string[];
        };
        if (find(body.email)) {
          return HttpResponse.json({ detail: "user already exists" }, { status: 409 });
        }
        const view = this.addUser(body.email, body.password, body.roles, {
          display_name: body.display_name,
          domains: body.domains,
          must_change_password: true,
        });
        return HttpResponse.json(view, { status: 201 });
      }),
      http.patch(at("users/:id"), async ({ request, params }) => {
        const caller = this.admin(request);
        if (caller instanceof Response) return caller;
        const user = this.users.get(String(params.id));
        if (!user) return HttpResponse.json({ detail: "no user" }, { status: 404 });
        user.view = { ...user.view, ...((await request.json()) as Partial<UserView>) };
        return HttpResponse.json(user.view);
      }),
      http.post(at("users/:id/unlock"), ({ request, params }) => {
        const caller = this.admin(request);
        if (caller instanceof Response) return caller;
        const user = this.users.get(String(params.id));
        if (!user) return HttpResponse.json({ detail: "no user" }, { status: 404 });
        user.view = { ...user.view, locked_until: null };
        return HttpResponse.json(user.view);
      }),
      http.post(at("users/:id/password"), async ({ request, params }) => {
        const caller = this.admin(request);
        if (caller instanceof Response) return caller;
        const user = this.users.get(String(params.id));
        if (!user) return HttpResponse.json({ detail: "no user" }, { status: 404 });
        user.password = ((await request.json()) as { new_password: string }).new_password;
        user.view = { ...user.view, must_change_password: true };
        return HttpResponse.json(user.view);
      }),
      http.get(at("role-mappings"), ({ request }) => {
        const caller = this.admin(request);
        if (caller instanceof Response) return caller;
        return HttpResponse.json(this.mappingsBody());
      }),
      http.put(at("role-mappings/:role"), async ({ request, params }) => {
        const caller = this.admin(request);
        if (caller instanceof Response) return caller;
        const { db_role } = (await request.json()) as { db_role: string | null };
        const role = String(params.role) as Role;
        if (db_role) this.mappings[role] = db_role;
        else Reflect.deleteProperty(this.mappings, role);
        return HttpResponse.json(this.mappingsBody());
      }),
    ];
  }
}
