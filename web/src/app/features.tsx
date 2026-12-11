import {
  ClipboardCheck,
  Database,
  FlaskConical,
  Layers,
  Bot,
  Lightbulb,
  MessageSquare,
  Server,
  ShieldCheck,
  SlidersHorizontal,
  Table2,
  TrendingUp,
  Users,
  type LucideIcon,
} from "lucide-react";
import type { ComponentType } from "react";

import { useAuth, type Role } from "../auth";
import { useConfig, type Feature, type RuntimeConfig } from "../config";
import { UsersAdminPage } from "../features/admin/UsersAdminPage";
import { AgentsPage } from "../features/agents/AgentsPage";
import { ApprovalsPage } from "../features/approvals/ApprovalsPage";
import { CatalogPage } from "../features/catalog/CatalogPage";
import { ChatPage } from "../features/chat/ChatPage";
import { ConfigurationPage } from "../features/configuration/ConfigurationPage";
import { EvalsPage } from "../features/evals/EvalsPage";
import { ForecastsPage } from "../features/forecasts/ForecastsPage";
import { InfraPage } from "../features/infra/InfraPage";
import { InsightsPage } from "../features/insights/InsightsPage";
import { ReviewPage } from "../features/review/ReviewPage";
import { SemanticPage } from "../features/semantic/SemanticPage";
import { SourcesPage } from "../features/sources/SourcesPage";

/**
 * A feature module: its page, nav label, and the roles that may use it. UI_FEATURES turns
 * modules on or off; UI_ROUTE_<FEATURE> gives each its path; roles hide what a user can't use.
 */
export interface FeatureModule {
  readonly key: Feature;
  readonly label: string;
  readonly roles: readonly Role[];
  readonly Page: ComponentType;
  readonly group: NavGroup;
  readonly icon: LucideIcon;
}

/** Sidebar sections, in order. */
export const NAV_GROUPS = ["Workspace", "Data", "Governance", "Administration"] as const;
export type NavGroup = (typeof NAV_GROUPS)[number];

const EVERYONE: readonly Role[] = [
  "viewer",
  "analyst",
  "data_engineer",
  "data_steward",
  "domain_head",
  "approver",
  "admin",
];

/** Registered features. Real pages replace the placeholders in the phase that builds them. */
export const FEATURE_MODULES: readonly FeatureModule[] = [
  { key: "chat", label: "Chat", roles: EVERYONE, Page: ChatPage, group: "Workspace", icon: MessageSquare },
  { key: "insights", label: "Insights", roles: EVERYONE, Page: InsightsPage, group: "Workspace", icon: Lightbulb },
  { key: "forecasts", label: "Forecasts", roles: EVERYONE, Page: ForecastsPage, group: "Workspace", icon: TrendingUp },
  {
    key: "sources",
    label: "Sources",
    roles: ["data_engineer", "admin"],
    Page: SourcesPage,
    group: "Data",
    icon: Database,
  },
  {
    key: "catalog",
    label: "Catalog",
    roles: ["data_engineer", "data_steward", "domain_head", "analyst", "admin"],
    Page: CatalogPage,
    group: "Data",
    icon: Table2,
  },
  {
    key: "semantic",
    label: "Semantic catalog",
    // READERS in app/routers/semantic.py; only stewards, domain heads and admins edit
    roles: ["analyst", "data_engineer", "data_steward", "domain_head", "admin"],
    Page: SemanticPage,
    group: "Data",
    icon: Layers,
  },
  {
    key: "review",
    label: "Review queue",
    roles: ["data_steward", "domain_head", "admin"],
    Page: ReviewPage,
    group: "Governance",
    icon: ClipboardCheck,
  },
  {
    key: "approvals",
    label: "Approvals",
    roles: ["approver", "admin"],
    Page: ApprovalsPage,
    group: "Governance",
    icon: ShieldCheck,
  },
  { key: "evals", label: "Evals", roles: ["analyst", "admin"], Page: EvalsPage, group: "Governance", icon: FlaskConical },
  { key: "admin", label: "Admin", roles: ["admin"], Page: UsersAdminPage, group: "Administration", icon: Users },
  { key: "agents", label: "Agents", roles: ["admin"], Page: AgentsPage, group: "Administration", icon: Bot },
  { key: "infra", label: "Infra", roles: ["admin"], Page: InfraPage, group: "Administration", icon: Server },
  {
    key: "configuration",
    label: "Configuration",
    roles: ["admin"],
    Page: ConfigurationPage,
    group: "Administration",
    icon: SlidersHorizontal,
  },
];

export function enabledFeatures(config: RuntimeConfig): FeatureModule[] {
  return FEATURE_MODULES.filter((module) => config.ui.features.includes(module.key));
}

/** Enabled features the signed-in user may use (for navigation). */
export function useVisibleFeatures(): FeatureModule[] {
  const auth = useAuth();
  return enabledFeatures(useConfig()).filter((module) => auth.hasAnyRole(module.roles));
}
