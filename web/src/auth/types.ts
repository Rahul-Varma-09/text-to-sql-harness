/** Mirrors harness.core.Role and the auth API's views (app/routers/auth.py). */

export const ROLES = [
  "viewer",
  "analyst",
  "data_engineer",
  "data_steward",
  "domain_head",
  "approver",
  "admin",
] as const;
export type Role = (typeof ROLES)[number];

/** One resource and the user's roles on it, as the enterprise login service sends them. */
export interface EnterpriseRoles {
  resource: string;
  userRoles: string[];
}

/** The signed-in session (GET auth/session): the enterprise profile plus the harness roles
 * that login earned. ``user_id`` is the enterprise login id; ``subject_id`` is the pseudonym
 * the harness records against everything the user does. */
export interface Me {
  session_id?: string | null;
  user_id: string;
  subject_id: string;
  full_name: string;
  city: string | null;
  granted_by: string;
  roles: EnterpriseRoles[];
  fc_codes: string[];
  logged_in_at: string;
  refresh_at: string;
  refreshed_at: string | null;
  token_validity: string | null;
  properties: Record<string, unknown>;
  admin: boolean;
  app_roles: Role[];
  domains: string[];
  db_role: string;
}

/** Someone who has signed in (admin list, GET auth/users); ``user_id`` is the pseudonym. */
export interface PersonView {
  user_id: string;
  display_name: string;
  roles: Role[];
  domains: string[];
  last_login_at: string;
}
