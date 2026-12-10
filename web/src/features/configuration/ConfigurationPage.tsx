/**
 * Configuration: the application's tunable settings, by category, as cards. Values are saved
 * in the metadata store and apply when the API and workers next start; .env keeps
 * connections and secrets, and its value returns when a saved one is reset.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  Bot,
  BrainCircuit,
  ClipboardCheck,
  Database,
  Gauge,
  Lightbulb,
  MessageSquare,
  Palette,
  RotateCcw,
  Search,
  ShieldCheck,
  Sparkles,
  Timer,
  TrendingUp,
  type LucideIcon,
} from "lucide-react";
import { useId, useMemo, useState, type FormEvent } from "react";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import {
  Alert,
  Badge,
  Button,
  controlClass,
  cx,
  EmptyState,
  errorText,
  formatTime,
  Loading,
  PageHeader,
  SearchInput,
  subPath,
} from "../../ui";
import {
  CONFIG_KEY,
  effective,
  type CategoryView,
  type ConfigurationView,
  type SettingView,
} from "./api";

const ICON: Record<string, LucideIcon> = {
  display: Palette,
  answers: MessageSquare,
  retrieval: Search,
  models: BrainCircuit,
  ingestion: Database,
  review: ClipboardCheck,
  drafting: Sparkles,
  insights: Lightbulb,
  forecasts: TrendingUp,
  agents: Bot,
  security: ShieldCheck,
  costs: Gauge,
  operations: Timer,
};

function hintFor(setting: SettingView): string | null {
  const { spec } = setting;
  const parts: string[] = [];
  if (spec.unit) parts.push(spec.unit);
  if (spec.minimum !== null)
    parts.push(`${spec.exclusive_minimum ? ">" : "≥"} ${spec.minimum}`);
  if (spec.maximum !== null) parts.push(`≤ ${spec.maximum}`);
  if (spec.kind === "list") parts.push("comma-separated");
  if (spec.kind === "schedule") parts.push("cron, e.g. 0 2 * * *");
  if (spec.optional) parts.push("may be empty");
  return parts.length ? parts.join(" · ") : null;
}

function Control({
  setting,
  value,
  onChange,
  id,
  describedBy,
}: {
  setting: SettingView;
  value: string;
  onChange: (value: string) => void;
  id: string;
  describedBy: string;
}) {
  const { spec } = setting;
  if (spec.kind === "boolean") {
    const on = value === "true";
    return (
      <button
        id={id}
        type="button"
        role="switch"
        aria-checked={on}
        aria-describedby={describedBy}
        onClick={() => onChange(on ? "false" : "true")}
        className={cx(
          "relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors",
          "focus:outline-none focus-visible:ring-2 focus-visible:ring-accent/40",
          on ? "bg-accent" : "bg-border-strong",
        )}
      >
        <span
          className={cx(
            "inline-block size-5 rounded-full bg-white shadow transition-transform",
            on ? "translate-x-5" : "translate-x-0.5",
          )}
        />
      </button>
    );
  }
  if (spec.kind === "choice") {
    return (
      <select
        id={id}
        aria-describedby={describedBy}
        className={cx(controlClass, "w-full")}
        value={value}
        onChange={(e) => onChange(e.target.value)}
      >
        {spec.options.map((o) => (
          <option key={o} value={o}>
            {o}
          </option>
        ))}
      </select>
    );
  }
  const numeric = spec.kind === "integer" || spec.kind === "number";
  return (
    <input
      id={id}
      aria-describedby={describedBy}
      className={cx(
        controlClass,
        "w-full",
        numeric && "tabular-nums",
        spec.kind !== "text" && "font-mono text-[13px]",
      )}
      type={numeric ? "number" : "text"}
      inputMode={
        numeric ? (spec.kind === "integer" ? "numeric" : "decimal") : undefined
      }
      step={spec.kind === "integer" ? 1 : "any"}
      min={spec.minimum ?? undefined}
      max={spec.maximum ?? undefined}
      value={value}
      onChange={(e) => onChange(e.target.value)}
    />
  );
}

function SettingCard({ setting }: { setting: SettingView }) {
  const api = useApi();
  const client = useQueryClient();
  const { ui } = useConfig();
  const id = useId();
  const current = effective(setting);
  const [draft, setDraft] = useState(current);
  const [shownFor, setShownFor] = useState(current);
  if (shownFor !== current) {
    // the server's value changed (saved, reset, refetched): show it
    setShownFor(current);
    setDraft(current);
  }
  const dirty = draft.trim() !== current;
  const refresh = (view: SettingView) => {
    client.setQueryData<ConfigurationView>(CONFIG_KEY, (old) =>
      old ? replace(old, view) : old,
    );
    void client.invalidateQueries({ queryKey: CONFIG_KEY });
  };
  const save = useMutation({
    mutationFn: () =>
      api.putJson<SettingView>("admin", subPath("config", setting.spec.key), {
        value: draft.trim(),
      }),
    onSuccess: refresh,
  });
  const reset = useMutation({
    mutationFn: () =>
      api.postJson<SettingView>(
        "admin",
        subPath("config", setting.spec.key, "reset"),
        {},
      ),
    onSuccess: refresh,
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (dirty) save.mutate();
  };
  const hint = hintFor(setting);
  const error = save.error ?? reset.error;
  return (
    <form
      aria-label={setting.spec.label}
      onSubmit={submit}
      className={cx(
        "flex flex-col gap-3 rounded-xl border bg-surface p-4 shadow-sm",
        setting.pending_restart ? "border-warning/50" : "border-border",
      )}
    >
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0 space-y-0.5">
          <label htmlFor={id} className="block text-sm font-semibold text-fg">
            {setting.spec.label}
          </label>
          <code className="block truncate text-[11px] text-subtle">
            {setting.spec.key}
          </code>
        </div>
        <div className="flex shrink-0 flex-wrap justify-end gap-1">
          {setting.saved_value !== null && <Badge tone="accent">Saved</Badge>}
          {setting.pending_restart && (
            <Badge tone="warning" dot>
              Restart pending
            </Badge>
          )}
        </div>
      </div>
      <p id={`${id}-about`} className="text-[13px] leading-5 text-muted">
        {setting.spec.description}
      </p>
      <div className="mt-auto space-y-1.5">
        <Control
          setting={setting}
          value={draft}
          onChange={setDraft}
          id={id}
          describedBy={`${id}-about`}
        />
        {hint && <p className="text-xs text-subtle">{hint}</p>}
      </div>
      {error && <Alert>{errorText(error)}</Alert>}
      <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3 text-xs text-subtle">
        <span className="min-w-0 truncate">
          {setting.saved_value !== null && setting.changed_by
            ? `Saved by ${setting.changed_by}, ${formatTime(setting.changed_at, ui.defaultLocale)} · .env: ${setting.env_value || "empty"}`
            : `.env value${setting.pending_restart ? "" : ", in use"}`}
          {setting.pending_restart &&
            ` · running: ${setting.running_value || "empty"}`}
        </span>
        <span className="flex gap-2">
          {setting.saved_value !== null && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              disabled={reset.isPending}
              onClick={() => reset.mutate()}
            >
              <RotateCcw aria-hidden className="size-3.5" />
              Reset
            </Button>
          )}
          {dirty && (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              onClick={() => setDraft(current)}
            >
              Cancel
            </Button>
          )}
          <Button
            type="submit"
            size="sm"
            variant="primary"
            disabled={!dirty || save.isPending}
          >
            {save.isPending ? "Saving…" : "Save"}
          </Button>
        </span>
      </div>
    </form>
  );
}

function replace(
  view: ConfigurationView,
  setting: SettingView,
): ConfigurationView {
  return {
    ...view,
    categories: view.categories.map((c) => ({
      ...c,
      settings: c.settings.map((s) =>
        s.spec.key === setting.spec.key ? setting : s,
      ),
    })),
  };
}

function matches(setting: SettingView, needle: string): boolean {
  const { spec } = setting;
  return `${spec.label} ${spec.key} ${spec.description}`
    .toLowerCase()
    .includes(needle);
}

function CategoryNav({
  categories,
  selected,
  onSelect,
}: {
  categories: CategoryView[];
  selected: string;
  onSelect: (id: string) => void;
}) {
  return (
    <nav aria-label="Categories" className="space-y-1 lg:sticky lg:top-4">
      {categories.map((category) => {
        const Icon = ICON[category.id] ?? Activity;
        const saved = category.settings.filter(
          (s) => s.saved_value !== null,
        ).length;
        const pending = category.settings.filter(
          (s) => s.pending_restart,
        ).length;
        const active = category.id === selected;
        return (
          <button
            key={category.id}
            type="button"
            aria-current={active ? "page" : undefined}
            onClick={() => onSelect(category.id)}
            className={cx(
              "flex w-full items-center gap-3 rounded-lg px-3 py-2 text-left text-sm transition-colors",
              active
                ? "bg-accent-soft font-medium text-accent"
                : "text-muted hover:bg-surface-muted hover:text-fg",
            )}
          >
            <Icon aria-hidden className="size-4 shrink-0" />
            <span className="min-w-0 flex-1 truncate">{category.title}</span>
            {pending > 0 ? (
              <span
                aria-label={`${pending} pending restart`}
                className="size-2 rounded-full bg-warning"
              />
            ) : saved > 0 ? (
              <span className="text-xs text-subtle tabular-nums">{saved}</span>
            ) : null}
          </button>
        );
      })}
    </nav>
  );
}

export function ConfigurationPage() {
  const api = useApi();
  const config = useQuery({
    queryKey: CONFIG_KEY,
    queryFn: () => api.getJson<ConfigurationView>("admin", "config"),
  });
  const [picked, setPicked] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const categories = useMemo(
    () => config.data?.categories ?? [],
    [config.data],
  );
  const needle = search.trim().toLowerCase();
  const shown = useMemo(
    () =>
      needle
        ? categories
            .map((c) => ({
              ...c,
              settings: c.settings.filter((s) => matches(s, needle)),
            }))
            .filter((c) => c.settings.length)
        : categories.filter((c) => c.id === (picked ?? categories[0]?.id)),
    [categories, needle, picked],
  );
  return (
    <section className="space-y-6">
      <PageHeader
        title="Configuration"
        description="Tunable settings, saved in the metadata store. Connections and secrets stay in .env; a saved value takes effect when the API and workers next restart."
      >
        <SearchInput
          label="Find a setting"
          value={search}
          onChange={setSearch}
          placeholder="Name, key or description"
          className="max-w-md"
        />
      </PageHeader>
      {config.isPending && <Loading>Loading settings…</Loading>}
      {config.isError && <Alert>{errorText(config.error)}</Alert>}
      {config.data && !config.data.persistent && (
        <Alert tone="accent">
          The metadata store is in memory (META_DB_ADAPTER=memory): saved values
          are lost when the API restarts.
        </Alert>
      )}
      {config.data && config.data.pending_restart > 0 && (
        <Alert tone="accent">
          {config.data.pending_restart === 1
            ? "1 setting differs"
            : `${config.data.pending_restart} settings differ`}{" "}
          from what the API is running with. Restart the API and workers to
          apply.
        </Alert>
      )}
      {config.data && (
        <div className="grid gap-6 lg:grid-cols-[15rem_minmax(0,1fr)]">
          <CategoryNav
            categories={categories}
            selected={needle ? "" : (picked ?? categories[0]?.id ?? "")}
            onSelect={(id) => {
              setSearch("");
              setPicked(id);
            }}
          />
          <div className="space-y-8">
            {shown.length === 0 && (
              <EmptyState icon={Search} title="No setting matches">
                Try another word, or clear the search.
              </EmptyState>
            )}
            {shown.map((category) => (
              <section
                key={category.id}
                aria-label={category.title}
                className="space-y-3"
              >
                <div>
                  <h2 className="text-base font-semibold text-fg">
                    {category.title}
                  </h2>
                  <p className="text-sm text-muted">{category.description}</p>
                </div>
                <div className="grid gap-3 xl:grid-cols-2">
                  {category.settings.map((setting) => (
                    <SettingCard key={setting.spec.key} setting={setting} />
                  ))}
                </div>
              </section>
            ))}
          </div>
        </div>
      )}
    </section>
  );
}
