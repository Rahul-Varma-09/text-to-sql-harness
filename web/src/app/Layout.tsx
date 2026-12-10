import { Activity, ChevronRight, LogOut, Menu, Monitor, Moon, Sun, X } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { NavLink, Outlet, useLocation } from "react-router";

import { useAuth } from "../auth";
import { useConfig } from "../config";
import { Badge, cx, useWideScreen, type Tone } from "../ui";
import { useAppearance, type Appearance } from "./appearance";
import { NAV_GROUPS, useVisibleFeatures, type FeatureModule } from "./features";

const ENV_TONE: Record<string, Tone> = { dev: "accent", staging: "warning", prod: "danger" };

const navClass = ({ isActive }: { isActive: boolean }) =>
  [
    "group relative flex h-9 items-center gap-3 rounded-lg px-3 text-sm font-medium transition-colors",
    isActive
      ? "bg-sidebar-active text-sidebar-fg shadow-sm"
      : "text-sidebar-muted hover:bg-sidebar-hover hover:text-sidebar-fg",
  ].join(" ");

function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  const letters = parts.length > 1 ? [parts[0], parts[parts.length - 1]] : [name.slice(0, 2)];
  return letters
    .map((p) => (p ?? "").charAt(0))
    .join("")
    .toUpperCase();
}

/** The app's navigation: a fixed column on wide screens, a drawer from the menu on narrow ones. */
function Sidebar({ features, drawer = false }: { features: FeatureModule[]; drawer?: boolean }) {
  const config = useConfig();
  return (
    <div
      className={cx(
        "flex h-screen w-60 shrink-0 flex-col border-r border-sidebar-border bg-sidebar text-sidebar-fg",
        drawer ? "shadow-lg" : "sticky top-0",
      )}
    >
      <div className="flex min-h-16 items-center gap-3 border-b border-sidebar-border px-4 py-3">
        <span aria-hidden className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-white text-sm font-bold text-accent shadow-sm">
          {initials(config.ui.appTitle)}
        </span>
        <span className="flex min-w-0 flex-col leading-tight">
          <span className="truncate text-lg font-bold tracking-tight text-sidebar-fg">{config.ui.appTitle}</span>
          {config.ui.appTagline && <span className="truncate text-xs text-sidebar-muted">{config.ui.appTagline}</span>}
        </span>
      </div>
      <nav aria-label="Main" className="flex-1 space-y-5 overflow-y-auto px-3 py-4">
        {NAV_GROUPS.map((group) => {
          const items = features.filter((f) => f.group === group);
          const extra = group === "Administration";
          if (items.length === 0 && !extra) return null;
          return (
            <div key={group} className="space-y-0.5">
              <p className="px-2.5 pb-1 text-[0.6875rem] font-semibold tracking-wider text-sidebar-muted uppercase">{group}</p>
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
      <p className="border-t border-sidebar-border px-4 py-3 text-xs text-sidebar-muted">
        {config.app.name} · {config.app.env}
      </p>
    </div>
  );
}

const MENU_ID = "app-menu";

/** The navigation drawer on narrow screens: modal while open, closed by a link, Escape or
 * the backdrop, and focus goes back to the menu button. */
function MenuDrawer({ features, onClose }: { features: FeatureModule[]; onClose: () => void }) {
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    panel.current?.querySelector<HTMLElement>("a, button")?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-40 flex">
      <div id={MENU_ID} ref={panel} role="dialog" aria-modal="true" aria-label="Menu" className="relative z-10">
        <Sidebar features={features} drawer />
        <button
          type="button"
          onClick={onClose}
          aria-label="Close menu"
          className="absolute top-3.5 right-3 flex size-7 items-center justify-center rounded-md text-muted hover:bg-surface-muted hover:text-fg"
        >
          <X aria-hidden className="size-4" />
        </button>
      </div>
      <button type="button" tabIndex={-1} aria-hidden onClick={onClose} className="flex-1 bg-fg/30" />
    </div>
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

function TopBar({
  features,
  menu,
  menuButton,
}: {
  features: FeatureModule[];
  /** On narrow screens: the drawer's state and its toggle. */
  menu: { open: boolean; toggle: () => void } | null;
  menuButton: RefObject<HTMLButtonElement | null>;
}) {
  const config = useConfig();
  const auth = useAuth();
  const current = useCurrent(features);
  const name = auth.me?.display_name ?? "Account";
  return (
    <header className="sticky top-0 z-20 flex h-16 shrink-0 items-center justify-between gap-2 border-b border-border bg-surface/90 px-3 shadow-xs backdrop-blur sm:gap-4 sm:px-6">
      {menu && (
        <button
          ref={menuButton}
          type="button"
          onClick={menu.toggle}
          aria-label="Menu"
          aria-expanded={menu.open}
          aria-controls={MENU_ID}
          className="flex size-8 shrink-0 items-center justify-center rounded-md text-muted hover:bg-surface-muted hover:text-fg"
        >
          <Menu aria-hidden className="size-4" />
        </button>
      )}
      <nav aria-label="Breadcrumb" className="flex min-w-0 flex-1 items-center gap-1.5 text-sm">
        {current && (
          <>
            <span className="hidden text-muted sm:inline">{current.group}</span>
            <ChevronRight aria-hidden className="hidden size-3.5 text-subtle sm:inline" />
            <span aria-current="page" className="truncate font-medium text-fg">
              {current.label}
            </span>
          </>
        )}
      </nav>
      <div className="flex shrink-0 items-center gap-2 sm:gap-3">
        <span className="hidden sm:inline-flex">
          <Badge tone={ENV_TONE[config.app.env] ?? "neutral"}>{config.app.env}</Badge>
        </span>
        <AppearanceSwitch />
        <NavLink
          to={config.uiRoutes.account}
          className="flex items-center gap-2 rounded-md py-1 pr-2 pl-1 hover:bg-surface-muted"
          title="Account"
        >
          {/* the name below includes the visible text (voice control says what it sees) */}
          <span className="sr-only">Account</span>
          <span aria-hidden className="flex size-8 items-center justify-center rounded-full bg-accent-soft text-xs font-semibold text-accent ring-1 ring-accent/30">
            {initials(name)}
          </span>
          <span className="hidden flex-col leading-tight md:flex">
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
  const wide = useWideScreen();
  const { pathname, search } = useLocation();
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const close = useCallback(() => setOpen(false), []);
  // following a link closes the drawer; so does growing to a wide screen
  const [where, setWhere] = useState(`${pathname}${search}`);
  if (where !== `${pathname}${search}`) {
    setWhere(`${pathname}${search}`);
    setOpen(false);
  }
  const showDrawer = open && !wide;
  // focus goes back to the menu button once the drawer has closed: only then is the page
  // behind it no longer inert (focusing it earlier is ignored by the browser)
  const wasOpen = useRef(false);
  useEffect(() => {
    if (wasOpen.current && !showDrawer && !wide) button.current?.focus();
    wasOpen.current = showDrawer;
  }, [showDrawer, wide]);
  return (
    <div className="flex min-h-screen bg-canvas text-fg">
      {wide && (
        <aside aria-label="Sidebar">
          <Sidebar features={features} />
        </aside>
      )}
      {showDrawer && <MenuDrawer features={features} onClose={close} />}
      {/* while the menu is open the page behind it can't be reached (a real modal) */}
      <div className="flex min-w-0 flex-1 flex-col" inert={showDrawer}>
        <TopBar
          features={features}
          menu={wide ? null : { open: showDrawer, toggle: () => setOpen((o) => !o) }}
          menuButton={button}
        />
        <main className="mx-auto w-full max-w-[100rem] flex-1 px-4 py-4 sm:px-6 sm:py-6">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
