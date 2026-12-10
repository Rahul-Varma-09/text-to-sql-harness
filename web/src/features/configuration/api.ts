/** Shapes of the Configuration API (admin/config; harness/configuration). */

export type SettingKind =
  "integer" | "number" | "boolean" | "choice" | "list" | "schedule" | "text";

export interface SettingSpec {
  key: string;
  label: string;
  description: string;
  kind: SettingKind;
  options: string[];
  minimum: number | null;
  exclusive_minimum: boolean;
  maximum: number | null;
  unit: string | null;
  optional: boolean;
}

export interface SettingView {
  spec: SettingSpec;
  /** What .env (or the process environment) says. */
  env_value: string;
  /** Saved here; null when .env's value applies. */
  saved_value: string | null;
  /** What the API started with. */
  running_value: string;
  pending_restart: boolean;
  changed_by: string | null;
  changed_at: string | null;
}

export interface CategoryView {
  id: string;
  title: string;
  description: string;
  settings: SettingView[];
}

export interface ConfigurationView {
  categories: CategoryView[];
  /** False with an in-memory metadata store: saved values are lost on restart. */
  persistent: boolean;
  pending_restart: number;
}

export const CONFIG_KEY = ["admin", "config"] as const;

/** The value a setting has once the app restarts. */
export const effective = (s: SettingView) => s.saved_value ?? s.env_value;
