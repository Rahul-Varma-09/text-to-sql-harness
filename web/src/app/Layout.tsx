import { Activity, ChevronRight, LogOut, Monitor, Moon, Sun } from "lucide-react";
import { NavLink, Outlet, useLocation } from "react-router";

import { useAuth } from "../auth";
import { useConfig } from "../config";
import { Badge, type Tone } from "../ui";
import { useAppearance, type Appearance } from "./appearance";
import { NAV_GROUPS, useVisibleFeatures, type FeatureModule } from "./features";

const ENV_TONE: Record<string, Tone> = { dev: "accent", staging: "warning", prod: "danger" };

const navClass = ({ isActive }: { isActive: boolean }) =>
  [
    "group flex h-8 items-center gap-2.5 rounded-md px-2.5 text-sm font-medium transition-colors",
    isActive ? "bg-accent-soft text-accent" : "text-muted hover:bg-surface-muted hover:text-fg",
  ].join(" ");

function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  const letters = parts.length > 1 ? [parts[0], parts[parts.length - 1]] : [name.slice(0, 2)];
  return letters
    .map((p) => (p ?? "").charAt(0))
    .join("")
    .toUpperCase();
}

function Sidebar({ features }: { features: FeatureModule[] }) {
  const config = useConfig();
  return (
    <aside className="sticky top-0 flex h-screen w-60 shrink-0 flex-col border-r border-border bg-surface">
      <div className="flex h-14 items-center gap-2.5 border-b border-border px-4">
        <span aria-hidden className="flex size-7 items-center justify-center rounded-md bg-accent text-xs font-bold text-accent-fg">
          {initials(config.ui.appTitle)}
        </span>
        <span className="truncate text-sm font-semibold text-fg">{config.ui.appTitle}</span>
      </div>
      <nav aria-label="Main" className="flex-1 space-y-5 overflow-y-auto px-3 py-4">
        {NAV_GROUPS.map((group) => {
          const items = features.filter((f) => f.group === group);
          const extra = group === "Administration";
          if (items.length === 0 && !extra) return null;
          return (
            <div key={group} className="space-y-0.5">
              <p className="px-2.5 pb-1 text-[0.6875rem] font-semibold tracking-wider text-subtle uppercase">{group}</p>
              {items.map(({ key, label, icon: Icon }) => (
                <NavLink key={key} to={config.uiRoutes[key]} className={navClass}>
                  <Icon aria-hidden className="size-4 shrink-0" />
                  {label}
                </NavLink>
              ))}
              {extra && (
                <NavLink to={config.uiRoutes.status} className={navClass}>
                  <Activity aria-hidden className="size-4 shrink-0" />
                  Status
                </NavLink>
              )}
            </div>
          );
        })}
      </nav>
      <p className="border-t border-border px-4 py-3 text-xs text-subtle">
        {config.app.name} · {config.app.env}
      </p>
    </aside>
  );
}

/** The page the URL is on, for the breadcrumb. */
function useCurrent(features: FeatureModule[]): { group: string; label: string } | null {
  const { pathname } = useLocation();
  const { uiRoutes } = useConfig();
  const feature = features.find((f) => pathname === uiRoutes[f.key] || pathname.startsWith(`${uiRoutes[f.key]}/`));
  if (feature) return { group: feature.group, label: feature.label };
  if (pathname === uiRoutes.status) return { group: "Administration", label: "Status" };
  if (pathname === uiRoutes.account) return { group: "Account", label: "Password" };
  return null;
}

const APPEARANCE_OPTIONS = [
  { value: "light", label: "Light", icon: Sun },
  { value: "dark", label: "Dark", icon: Moon },
  { value: "system", label: "System", icon: Monitor },
] as const;

/** Light, dark or follow the OS: three icon buttons, one radio group. */
function AppearanceSwitch() {
  const [appearance, setAppearance] = useAppearance();
  return (
    <div role="radiogroup" aria-label="Appearance" className="flex h-8 items-center rounded-md border border-border bg-surface-muted p-0.5">
      {APPEARANCE_OPTIONS.map(({ value, label, icon: Icon }) => (
        <button
          key={value}
          type="button"
          role="radio"
          aria-checked={appearance === value}
          aria-label={label}
          title={label}
          onClick={() => setAppearance(value as Appearance)}
          className={`flex size-7 items-center justify-center rounded ${
            appearance === value ? "bg-surface text-fg shadow-xs" : "text-muted hover:text-fg"
          }`}
        >
          <Icon aria-hidden className="size-3.5" />
        </button>
      ))}
    </div>
  );
}

function TopBar({ features }: { features: FeatureModule[] }) {
  const config = useConfig();
  const auth = useAuth();
  const current = useCurrent(features);
  const name = auth.me?.display_name ?? "Account";
  return (
    <header className="sticky top-0 z-20 flex h-14 shrink-0 items-center justify-between gap-4 border-b border-border bg-surface/95 px-6 backdrop-blur">
      <nav aria-label="Breadcrumb" className="flex min-w-0 items-center gap-1.5 text-sm">
        {current && (
          <>
            <span className="text-muted">{current.group}</span>
            <ChevronRight aria-hidden className="size-3.5 text-subtle" />
            <span aria-current="page" className="truncate font-medium text-fg">
              {current.label}
            </span>
          </>
        )}
      </nav>
      <div className="flex items-center gap-3">
        <Badge tone={ENV_TONE[config.app.env] ?? "neutral"}>{config.app.env}</Badge>
        <AppearanceSwitch />
        <NavLink
          to={config.uiRoutes.account}
          className="flex items-center gap-2 rounded-md py-1 pr-2 pl-1 hover:bg-surface-muted"
          title="Account"
        >
          <span aria-hidden className="flex size-7 items-center justify-center rounded-full bg-surface-muted text-xs font-semibold text-fg ring-1 ring-border">
            {initials(name)}
          </span>
          <span className="flex flex-col leading-tight">
            <span className="text-sm font-medium text-fg">{name}</span>
            <span className="text-xs text-muted">{auth.me?.roles.join(", ").replaceAll("_", " ")}</span>
          </span>
        </NavLink>
        <button
          type="button"
          onClick={() => void auth.logout()}
          aria-label="Sign out"
          title="Sign out"
          className="flex size-8 items-center justify-center rounded-md text-muted hover:bg-surface-muted hover:text-fg"
        >
          <LogOut aria-hidden className="size-4" />
        </button>
      </div>
    </header>
  );
}

export function Layout() {
  const features = useVisibleFeatures();
  return (
    <div className="flex min-h-screen bg-canvas text-fg">
      <Sidebar features={features} />
      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar features={features} />
        <main className="mx-auto w-full max-w-[100rem] flex-1 px-6 py-6">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
