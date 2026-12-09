/**
 * The shared UI kit: every page builds from these, so spacing, type, colour and behaviour stay
 * the same across the app. Design tokens only (src/styles/index.css); no raw colours.
 */
import {
  AlertCircle,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  Info,
  Search,
  type LucideIcon,
} from "lucide-react";
import {
  useId,
  type ButtonHTMLAttributes,
  type ReactNode,
  type SelectHTMLAttributes,
  type ThHTMLAttributes,
} from "react";

/** Joins class names, skipping falsy parts. */
export const cx = (...parts: (string | false | null | undefined)[]) => parts.filter(Boolean).join(" ");

// ------------------------------------------------------------------ buttons

type Variant = "primary" | "secondary" | "ghost" | "danger";
type Size = "sm" | "md";

const VARIANT: Record<Variant, string> = {
  primary: "bg-accent text-accent-fg hover:bg-accent-hover border border-transparent shadow-xs",
  secondary: "bg-surface text-fg border border-border-strong hover:bg-surface-muted shadow-xs",
  ghost: "text-muted border border-transparent hover:bg-surface-muted hover:text-fg",
  danger: "bg-surface text-danger border border-border-strong hover:bg-danger-soft shadow-xs",
};
const SIZE: Record<Size, string> = {
  sm: "h-7 px-2.5 text-xs gap-1.5",
  md: "h-8 px-3 text-sm gap-2",
};

/** Classes for a button-looking element (links styled as buttons use this too). */
export const buttonClass = (variant: Variant = "secondary", size: Size = "md") =>
  cx(
    "inline-flex shrink-0 items-center justify-center rounded-md font-medium whitespace-nowrap",
    "transition-colors disabled:pointer-events-none disabled:opacity-50",
    VARIANT[variant],
    SIZE[size],
  );

export function Button({
  variant = "secondary",
  size = "md",
  icon: Icon,
  className,
  children,
  type = "button",
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant; size?: Size; icon?: LucideIcon }) {
  return (
    <button type={type} className={cx(buttonClass(variant, size), className)} {...props}>
      {Icon && <Icon aria-hidden className={size === "sm" ? "size-3.5" : "size-4"} />}
      {children}
    </button>
  );
}

// ------------------------------------------------------------------ badges

export type Tone = "neutral" | "accent" | "success" | "warning" | "danger";

const TONE: Record<Tone, string> = {
  neutral: "bg-surface-muted text-muted ring-border",
  accent: "bg-accent-soft text-accent ring-accent/25",
  success: "bg-success-soft text-success ring-success/25",
  warning: "bg-warning-soft text-warning ring-warning/30",
  danger: "bg-danger-soft text-danger ring-danger/25",
};

export function Badge({
  tone = "neutral",
  children,
  dot,
}: {
  tone?: Tone | undefined;
  children: ReactNode;
  dot?: boolean | undefined;
}) {
  return (
    <span
      className={cx(
        "inline-flex items-center gap-1 rounded-full px-2 py-px text-xs font-medium whitespace-nowrap ring-1 ring-inset",
        TONE[tone],
      )}
    >
      {dot && <span aria-hidden className="size-1.5 rounded-full bg-current" />}
      {children}
    </span>
  );
}

/** Tones for the states the app shows: artifact tiers and decisions, run and job states. */
const STATUS_TONE: Record<string, Tone> = {
  approved: "success",
  auto_accepted: "success",
  succeeded: "success",
  provisional: "accent",
  review: "warning",
  running: "accent",
  queued: "accent",
  rejected: "danger",
  failed: "danger",
  hidden: "neutral",
  proposed: "neutral",
  abandoned: "neutral",
};

export function StatusBadge({ status, label }: { status: string; label?: string }) {
  return (
    <Badge tone={STATUS_TONE[status] ?? "neutral"} dot>
      {label ?? status.replaceAll("_", " ")}
    </Badge>
  );
}

// ------------------------------------------------------------------ page structure

export function PageHeader({
  title,
  description,
  actions,
  children,
}: {
  title: string;
  description?: ReactNode | undefined;
  actions?: ReactNode | undefined;
  children?: ReactNode | undefined;
}) {
  return (
    <header className="space-y-4 pb-1">
      <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <div className="min-w-0 space-y-1">
          <h1 className="text-2xl font-semibold tracking-tight text-fg">{title}</h1>
          {description && <p className="max-w-3xl text-sm text-muted">{description}</p>}
        </div>
        {actions && <div className="flex shrink-0 flex-wrap items-center gap-2 pt-0.5">{actions}</div>}
      </div>
      {children}
    </header>
  );
}

export function Card({
  title,
  description,
  actions,
  children,
  label,
  flush,
  className,
}: {
  title?: ReactNode | undefined;
  description?: ReactNode | undefined;
  actions?: ReactNode | undefined;
  children: ReactNode;
  /** Accessible name when the title isn't plain text. */
  label?: string | undefined;
  /** No body padding (a table fills the card). */
  flush?: boolean | undefined;
  className?: string | undefined;
}) {
  const headingId = useId();
  const named = label ?? (typeof title === "string" ? title : undefined);
  return (
    <section
      aria-label={named}
      aria-labelledby={named ? undefined : title ? headingId : undefined}
      className={cx("rounded-xl border border-border bg-surface shadow-sm", className)}
    >
      {(title || actions) && (
        <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border px-5 py-3.5">
          <div className="min-w-0">
            {title && (
              <h2 id={headingId} className="text-base font-semibold text-fg">
                {title}
              </h2>
            )}
            {description && <p className="text-xs text-muted">{description}</p>}
          </div>
          {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
        </div>
      )}
      <div className={flush ? undefined : "p-5"}>{children}</div>
    </section>
  );
}

/** A row of filters and actions above a list or table. */
export function Toolbar({ children, label = "Filters" }: { children: ReactNode; label?: string }) {
  return (
    <div role="group" aria-label={label} className="flex flex-wrap items-end gap-3">
      {children}
    </div>
  );
}

// ------------------------------------------------------------------ form controls

export const controlClass = cx(
  "h-8 rounded-md border border-border-strong bg-surface px-2.5 text-sm text-fg shadow-xs",
  "placeholder:text-subtle focus:border-accent focus:outline-none focus:ring-2 focus:ring-accent/20",
  "disabled:opacity-60",
);

export function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="flex min-w-0 flex-col gap-1">
      <span className="text-xs font-medium text-muted">{label}</span>
      {children}
      {hint && <span className="text-xs text-subtle">{hint}</span>}
    </label>
  );
}

export function SearchInput({
  label,
  value,
  onChange,
  placeholder,
  className,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  placeholder?: string;
  className?: string;
}) {
  return (
    <label className={cx("flex min-w-0 flex-col gap-1", className)}>
      <span className="text-xs font-medium text-muted">{label}</span>
      <span className="relative block">
        <Search aria-hidden className="pointer-events-none absolute top-2 left-2.5 size-4 text-subtle" />
        <input
          type="search"
          className={cx(controlClass, "w-full pl-8")}
          value={value}
          placeholder={placeholder}
          onChange={(e) => onChange(e.target.value)}
        />
      </span>
    </label>
  );
}

export interface Option {
  value: string;
  label: string;
}

export function Select({
  label,
  value,
  onChange,
  options,
  className,
  inline,
  ...props
}: Omit<SelectHTMLAttributes<HTMLSelectElement>, "onChange"> & {
  label: string;
  value: string;
  onChange: (value: string) => void;
  options: readonly Option[];
  /** Label beside the control instead of above it (a compact "Sort" in a list header). */
  inline?: boolean | undefined;
}) {
  return (
    <label className={cx("flex min-w-0", inline ? "items-center gap-2" : "flex-col gap-1", className)}>
      <span className="text-xs font-medium whitespace-nowrap text-muted">{label}</span>
      <span className="relative block min-w-0 flex-1">
        <select
          className={cx(controlClass, "w-full cursor-pointer appearance-none truncate pr-8", inline && "h-7 text-xs")}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          {...props}
        >
          {options.map((o) => (
            <option key={o.value} value={o.value}>
              {o.label}
            </option>
          ))}
        </select>
        <ChevronDown
          aria-hidden
          className={cx("pointer-events-none absolute right-2.5 size-4 text-subtle", inline ? "top-1.5" : "top-2")}
        />
      </span>
    </label>
  );
}

/** Mutually exclusive quick filters, shown as one segmented control. */
export function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: readonly { value: T; label: string; count?: number }[];
  onChange: (value: T) => void;
}) {
  return (
    <div className="flex flex-col gap-1">
      <span className="text-xs font-medium text-muted">{label}</span>
      <div role="radiogroup" aria-label={label} className="inline-flex h-8 rounded-md border border-border-strong bg-surface-muted p-0.5">
        {options.map((o) => (
          <button
            key={o.value}
            type="button"
            role="radio"
            aria-checked={value === o.value}
            onClick={() => onChange(o.value)}
            className={cx(
              "inline-flex items-center gap-1.5 rounded px-2.5 text-xs font-medium",
              value === o.value ? "bg-surface text-fg shadow-xs" : "text-muted hover:text-fg",
            )}
          >
            {o.label}
            {o.count !== undefined && <span className="text-subtle tabular-nums">{o.count}</span>}
          </button>
        ))}
      </div>
    </div>
  );
}

// ------------------------------------------------------------------ data display

export function StatTile({
  label,
  value,
  hint,
  tone,
  active,
  onClick,
}: {
  label: string;
  value: ReactNode;
  hint?: ReactNode | undefined;
  tone?: Tone | undefined;
  active?: boolean | undefined;
  onClick?: (() => void) | undefined;
}) {
  const body = (
    <>
      <span className="flex items-center gap-1.5 text-xs font-medium text-muted">
        {tone && <span aria-hidden className={cx("size-2 rounded-full", DOT[tone])} />}
        {label}
      </span>
      <span data-numeric className="text-2xl font-semibold tracking-tight text-fg">
        {value}
      </span>
      {hint && <span className="text-xs text-subtle">{hint}</span>}
    </>
  );
  const frame = cx(
    "flex flex-col gap-1 rounded-xl border bg-surface px-4 py-3.5 text-left shadow-sm transition-colors",
    active ? "border-accent ring-2 ring-accent/15" : "border-border",
  );
  return onClick ? (
    <button type="button" aria-pressed={active} onClick={onClick} className={cx(frame, "hover:border-border-strong")}>
      {body}
    </button>
  ) : (
    <div className={frame}>{body}</div>
  );
}

const DOT: Record<Tone, string> = {
  neutral: "bg-subtle",
  accent: "bg-accent",
  success: "bg-success",
  warning: "bg-warning",
  danger: "bg-danger",
};

/** A thin bar for a 0..1 value (confidence, null share, evidence score). */
export function Meter({ value, label, tone = "accent" }: { value: number; label: string; tone?: Tone }) {
  const width = `${Math.round(Math.max(0, Math.min(1, value)) * 100)}%`;
  return (
    <div
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={1}
      aria-valuenow={value}
      className="h-1.5 w-full overflow-hidden rounded-full bg-surface-muted"
    >
      <div className={cx("h-full rounded-full", DOT[tone])} style={{ width }} />
    </div>
  );
}

/** A labelled bar for work under way, 0..100 percent; the percent is shown beside it. */
export function ProgressBar({ percent, label }: { percent: number; label: string }) {
  const value = Math.round(Math.max(0, Math.min(100, percent)));
  return (
    <div className="flex items-center gap-3">
      <div
        role="progressbar"
        aria-label={label}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={value}
        className="h-2 w-full overflow-hidden rounded-full bg-surface-muted"
      >
        <div className="h-full rounded-full bg-accent transition-[width] duration-300" style={{ width: `${value}%` }} />
      </div>
      <span className="w-10 shrink-0 text-right text-sm font-medium tabular-nums text-fg">{value}%</span>
    </div>
  );
}

export function KeyValues({ items }: { items: readonly (readonly [string, ReactNode])[] }) {
  return (
    <dl className="grid grid-cols-[repeat(auto-fill,minmax(9rem,1fr))] gap-x-6 gap-y-3">
      {items.map(([label, value]) => (
        <div key={label} className="min-w-0">
          <dt className="text-xs font-medium text-muted">{label}</dt>
          <dd className="truncate text-sm text-fg">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

// ------------------------------------------------------------------ tables

export const table = {
  wrap: "overflow-x-auto",
  table: "w-full border-collapse text-sm",
  head: "sticky top-0 z-10 bg-surface-muted text-left text-xs font-semibold tracking-wide text-muted uppercase",
  th: "border-b border-border px-3 py-2.5 whitespace-nowrap",
  row: "border-b border-border last:border-b-0 hover:bg-surface-muted/60",
  td: "px-3 py-2 align-top",
  num: "px-3 py-2 text-right align-top tabular-nums",
} as const;

/** A region that scrolls sideways (a wide table): focusable and named, so a keyboard user
 * can reach it and scroll it with the arrow keys (WCAG 2.1.1). */
export function ScrollRegion({ label, className, children }: { label: string; className?: string; children: ReactNode }) {
  return (
    // a scroll container must take focus
    <div role="region" aria-label={label} tabIndex={0} className={cx(table.wrap, "focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent", className)}>
      {children}
    </div>
  );
}

export type SortDirection = "asc" | "desc";
export interface SortState<K extends string> {
  key: K;
  direction: SortDirection;
}

/** A header cell that sorts its column; ``aria-sort`` tells assistive tech the order. */
export function SortHeader<K extends string>({
  label,
  column,
  sort,
  onSort,
  align = "left",
  ...props
}: ThHTMLAttributes<HTMLTableCellElement> & {
  label: string;
  column: K;
  sort: SortState<K>;
  onSort: (next: SortState<K>) => void;
  align?: "left" | "right";
}) {
  const active = sort.key === column;
  const Icon = !active ? ArrowUpDown : sort.direction === "asc" ? ArrowUp : ArrowDown;
  return (
    <th
      scope="col"
      aria-sort={active ? (sort.direction === "asc" ? "ascending" : "descending") : "none"}
      className={cx(table.th, align === "right" && "text-right")}
      {...props}
    >
      <button
        type="button"
        onClick={() =>
          onSort({ key: column, direction: active && sort.direction === "desc" ? "asc" : active ? "desc" : "asc" })
        }
        className={cx("inline-flex items-center gap-1 hover:text-fg", active && "text-fg")}
      >
        {label}
        <Icon aria-hidden className={cx("size-3", !active && "opacity-40")} />
      </button>
    </th>
  );
}

/** Sorts by a key's value: numbers numerically, text case-insensitively, empty values last. */
export function sortBy<T, K extends string>(rows: readonly T[], sort: SortState<K>, value: (row: T, key: K) => unknown): T[] {
  const sign = sort.direction === "asc" ? 1 : -1;
  return [...rows].sort((a, b) => {
    const x = value(a, sort.key);
    const y = value(b, sort.key);
    if (x === y) return 0;
    if (x === null || x === undefined || x === "") return 1;
    if (y === null || y === undefined || y === "") return -1;
    if (typeof x === "number" && typeof y === "number") return (x - y) * sign;
    return String(x).localeCompare(String(y), undefined, { sensitivity: "base", numeric: true }) * sign;
  });
}

export function Pagination({
  page,
  pages,
  summary,
  onPage,
}: {
  page: number;
  pages: number;
  summary?: ReactNode;
  onPage: (page: number) => void;
}) {
  return (
    <nav aria-label="Pages" className="flex items-center justify-between gap-3 px-1 text-xs text-muted">
      <span>{summary}</span>
      <span className="flex items-center gap-2">
        <span>
          Page {page + 1} of {pages}
        </span>
        <Button size="sm" variant="secondary" icon={ChevronLeft} disabled={page === 0} onClick={() => onPage(page - 1)}>
          Previous
        </Button>
        <Button size="sm" variant="secondary" disabled={page + 1 >= pages} onClick={() => onPage(page + 1)}>
          Next
          <ChevronRight aria-hidden className="size-3.5" />
        </Button>
      </span>
    </nav>
  );
}

// ------------------------------------------------------------------ states

export function EmptyState({
  icon: Icon = Info,
  title,
  children,
  action,
}: {
  icon?: LucideIcon;
  title: string;
  children?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="flex flex-col items-center gap-2 px-6 py-12 text-center">
      <span className="flex size-10 items-center justify-center rounded-full bg-surface-muted">
        <Icon aria-hidden className="size-5 text-subtle" />
      </span>
      <p className="text-base font-medium text-fg">{title}</p>
      {children && <div className="max-w-md text-sm text-muted">{children}</div>}
      {action && <div className="mt-2">{action}</div>}
    </div>
  );
}

export function Alert({
  tone = "danger",
  role,
  children,
}: {
  tone?: "danger" | "success" | "accent";
  /** Defaults: ``alert`` for danger, ``status`` otherwise. A result the user asked for is a
   * status even when it is bad news (a failed connection test). */
  role?: "alert" | "status";
  children: ReactNode;
}) {
  const Icon = tone === "danger" ? AlertCircle : tone === "success" ? CheckCircle2 : Info;
  const style = {
    danger: "border-danger/30 bg-danger-soft text-danger",
    success: "border-success/30 bg-success-soft text-success",
    accent: "border-accent/30 bg-accent-soft text-accent",
  }[tone];
  return (
    <div
      role={role ?? (tone === "danger" ? "alert" : "status")}
      className={cx("flex items-start gap-2 rounded-md border px-3 py-2 text-sm", style)}
    >
      <Icon aria-hidden className="mt-0.5 size-4 shrink-0" />
      <div className="min-w-0 text-fg">{children}</div>
    </div>
  );
}

/** Placeholder rows while a table loads. */
export function LoadingRows({ columns, rows = 5 }: { columns: number; rows?: number }) {
  return (
    <>
      {Array.from({ length: rows }, (_, r) => (
        <tr key={r} aria-hidden className="border-b border-border">
          {Array.from({ length: columns }, (_, c) => (
            <td key={c} className="px-3 py-3">
              <span className="block h-3 animate-pulse rounded bg-surface-muted" style={{ width: `${50 + ((r + c) % 4) * 12}%` }} />
            </td>
          ))}
        </tr>
      ))}
    </>
  );
}

export function Loading({ children = "Loading…" }: { children?: ReactNode }) {
  return (
    <p className="flex items-center gap-2 py-6 text-sm text-muted">
      <span aria-hidden className="size-3.5 animate-spin rounded-full border-2 border-border-strong border-t-accent" />
      {children}
    </p>
  );
}

// ------------------------------------------------------------------ tabs

export function Tabs<T extends string>({
  label,
  value,
  tabs,
  onChange,
}: {
  label: string;
  value: T;
  tabs: readonly { value: T; label: string; count?: number }[];
  onChange: (value: T) => void;
}) {
  return (
    // labels never wrap; on a narrow screen the bar scrolls sideways instead
    <div role="tablist" aria-label={label} className="flex gap-4 overflow-x-auto border-b border-border">
      {tabs.map((t) => (
        <button
          key={t.value}
          type="button"
          role="tab"
          aria-selected={value === t.value}
          onClick={() => onChange(t.value)}
          className={cx(
            "-mb-px inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap border-b-2 px-0.5 pb-2 text-sm font-medium",
            value === t.value ? "border-accent text-fg" : "border-transparent text-muted hover:text-fg",
          )}
        >
          {t.label}
          {t.count !== undefined && (
            <span className="rounded-full bg-surface-muted px-1.5 text-xs text-muted tabular-nums">{t.count}</span>
          )}
        </button>
      ))}
    </div>
  );
}
