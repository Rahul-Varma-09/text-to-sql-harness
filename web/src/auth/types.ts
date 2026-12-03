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

export interface UserView {
  user_id: string;
  email: string;
  display_name: string;
  roles: Role[];
  domains: string[];
  is_active: boolean;
  must_change_password: boolean;
  locked_until: string | null;
  last_login_at: string | null;
}

export interface Me extends UserView {
  db_role: string;
}

export interface TokenResponse {
  access_token: string;
  token_type: string;
  expires_in: number;
}
