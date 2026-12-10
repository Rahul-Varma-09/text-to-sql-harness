import { http, HttpResponse, type HttpHandler } from "msw";

import { createApiClient } from "../api";
import type { Me, PersonView, Role } from "../auth";
import type { RuntimeConfig } from "../config";

interface FakeUser {
  /** The enterprise login id. */
  login: string;
  password: string;
  view: PersonView;
  city: string | null;
}

/**
 * An in-memory stand-in for the auth API (app/routers/auth.py), served through MSW at the
 * URLs the route config gives. Node's fetch keeps no cookies, so the session cookie is
 * modelled as ``sessionUser``: whoever it names is signed in.
 */
export class FakeAuthBackend {
  readonly users = new Map<string, FakeUser>();
  sessionUser: string | null = null;
  sessionChecks = 0;
  rateLimited = false;
  unavailable = false;
  mappings: Partial<Record<Role, string>> = {};
  private seq = 0;
  private loggedInAt = "2026-12-10T09:30:00Z";

  constructor(private readonly config: RuntimeConfig) {}

  /** A person the enterprise service knows, who gets ``roles`` here. ``login`` is their
   * enterprise user id; the returned view carries the harness's pseudonymous id. */
  addUser(login: string, password: string, roles: Role[], extra: Partial<PersonView> = {}): PersonView {
    const view: PersonView = {
      user_id: `u:${String(++this.seq).padStart(24, "0")}`,
      display_name: login.split("@")[0] ?? login,
      roles,
      domains: roles.includes("domain_head") ? ["sales"] : [],
      last_login_at: this.loggedInAt,
      ...extra,
    };
    this.users.set(view.user_id, { login, password, view, city: "Mumbai" });
    return view;
  }

  /** Sign ``user`` in as if the session cookie were already set. */
  signIn(user: PersonView) {
    this.sessionUser = user.user_id;
  }

  /** The session ends on the server (expired, or the enterprise service ended the token). */
  endSession() {
    this.sessionUser = null;
  }

  private me(user: FakeUser): Me {
    const { view } = user;
    return {
      user_id: user.login,
      subject_id: view.user_id,
      full_name: view.display_name,
      city: user.city,
      granted_by: view.roles.includes("admin") ? "clairvoyant-ai:appowner" : "clairvoyant-ai:bose_analyst",
      roles: [{ resource: "clairvoyant-ai", userRoles: [view.roles.includes("admin") ? "appowner" : "bose_analyst"] }],
      fc_codes: [],
      logged_in_at: this.loggedInAt,
      refresh_at: "2026-12-10T11:00:00Z",
      refreshed_at: null,
      token_validity: null,
      properties: {},
      admin: view.roles.includes("admin"),
      app_roles: view.roles,
      domains: view.domains,
      db_role: this.mappings[view.roles[0] ?? "viewer"] ?? "harness_ro",
    };
  }

  private caller(): FakeUser | null {
    return this.sessionUser ? (this.users.get(this.sessionUser) ?? null) : null;
  }

  private admin(): FakeUser | HttpResponse<{ detail: string }> {
    const caller = this.caller();
    if (!caller) return HttpResponse.json({ detail: "not logged in or the session ended" }, { status: 401 });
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
    const find = (login: string) => [...this.users.values()].find((u) => u.login === login);

    return [
      http.get(at("config"), () => HttpResponse.json({ enabled: true })),
      http.post(at("sessions"), async ({ request }) => {
        if (this.rateLimited) return HttpResponse.json({ detail: "too many" }, { status: 429 });
        if (this.unavailable) return HttpResponse.json({ detail: "unavailable" }, { status: 503 });
        const { userId, password } = (await request.json()) as { userId: string; password: string };
        const user = find(userId);
        if (!user || user.password !== password) {
          return HttpResponse.json({ detail: "wrong user id or password" }, { status: 401 });
        }
        this.sessionUser = user.view.user_id;
        return HttpResponse.json({ ...this.me(user), session_id: `sess-${++this.seq}` }, { status: 201 });
      }),
      http.get(at("session"), () => {
        this.sessionChecks += 1;
        const user = this.caller();
        if (!user) return HttpResponse.json({ detail: "not logged in or the session ended" }, { status: 401 });
        return HttpResponse.json(this.me(user));
      }),
      http.delete(at("session"), () => {
        this.sessionUser = null;
        return new HttpResponse(null, { status: 204 });
      }),
      http.get(at("users"), () => {
        const caller = this.admin();
        if (caller instanceof Response) return caller;
        const views = [...this.users.values()].map((u) => u.view);
        return HttpResponse.json(views.sort((a, b) => a.display_name.localeCompare(b.display_name)));
      }),
      http.get(at("role-mappings"), () => {
        const caller = this.admin();
        if (caller instanceof Response) return caller;
        return HttpResponse.json(this.mappingsBody());
      }),
      http.put(at("role-mappings/:role"), async ({ request, params }) => {
        const caller = this.admin();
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
