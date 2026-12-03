/**
 * What a turn shows when it isn't a full answer (P4.5): the assistant abstaining (it needs
 * more detail, the question is out of scope or refused, the lane isn't available yet, the
 * data can't answer it), a failure with what to do about it, and a partial answer (stopped,
 * or written from a template). Each says what happened and what the user can do next.
 */
import {
  AlertTriangle,
  Ban,
  Clock,
  CornerDownLeft,
  FileQuestion,
  HelpCircle,
  Info,
  Lock,
  type LucideIcon,
  RefreshCw,
  RotateCcw,
  SearchX,
  Unplug,
} from "lucide-react";
import type { ReactNode } from "react";
import { Link } from "react-router";

import { useConfig } from "../../config";
import { Button, cx } from "../../ui";
import type { Outcome } from "./types";
import type { Turn } from "./useChat";

type Tone = "accent" | "warning" | "danger";

const TONE: Record<Tone, string> = {
  accent: "border-accent/30 bg-accent-soft",
  warning: "border-warning/30 bg-warning-soft",
  danger: "border-danger/30 bg-danger-soft",
};
const ICON_TONE: Record<Tone, string> = { accent: "text-accent", warning: "text-warning", danger: "text-danger" };

function Notice({
  icon: Icon,
  tone,
  title,
  role = "status",
  children,
}: {
  icon: LucideIcon;
  tone: Tone;
  title: string;
  role?: "status" | "alert";
  children?: ReactNode;
}) {
  return (
    <section role={role} aria-label={title} className={cx("flex gap-3 rounded-md border px-3 py-2.5", TONE[tone])}>
      <Icon aria-hidden className={cx("mt-0.5 size-4 shrink-0", ICON_TONE[tone])} />
      <div className="min-w-0 space-y-1.5 text-sm text-fg">
        <p className="font-medium">{title}</p>
        {children}
      </div>
    </section>
  );
}

// ------------------------------------------------------------------ abstaining

type Abstain = Exclude<Outcome, "answered" | "failed">;

const ABSTAIN: Record<Abstain, { icon: LucideIcon; tone: Tone; title: string }> = {
  clarify: { icon: HelpCircle, tone: "accent", title: "I need a little more detail" },
  out_of_scope: { icon: Ban, tone: "accent", title: "That's outside what I can answer" },
  refused: { icon: Lock, tone: "danger", title: "I can't help with that" },
  not_available: { icon: Clock, tone: "accent", title: "Not available yet" },
  cannot_answer: { icon: FileQuestion, tone: "warning", title: "The data can't answer this yet" },
};

/** A turn that ended without an answer by design. */
export function AbstainState({ turn }: { turn: Turn }) {
  const config = useConfig();
  const outcome = turn.done?.outcome;
  if (!outcome || outcome === "answered" || outcome === "failed") return null;
  const { icon, tone, title } = ABSTAIN[outcome];
  const message = outcome === "clarify" ? turn.lane?.clarification || turn.done?.message : turn.done?.message;
  const semantic = config.ui.features.includes("semantic") ? config.uiRoutes.semantic : null;
  return (
    <Notice icon={icon} tone={tone} title={title}>
      {message && <p className="text-fg">{message}</p>}
      {outcome === "clarify" && (
        <p className="flex items-center gap-1.5 text-xs text-muted">
          <CornerDownLeft aria-hidden className="size-3.5" /> Reply below with the detail and I'll answer.
        </p>
      )}
      {outcome === "out_of_scope" && (
        <p className="text-xs text-muted">Ask about your business data, e.g. “Orders by status last month”.</p>
      )}
      {outcome === "not_available" && (
        <p className="text-xs text-muted">Questions about totals, counts and trends, broken down or filtered, work now.</p>
      )}
      {outcome === "cannot_answer" && (
        <p className="text-xs text-muted">
          {semantic ? (
            <>
              See what you can ask about in the{" "}
              <Link to={semantic} className="font-medium text-accent underline">
                semantic catalog
              </Link>
              , or ask a data steward to add what's missing.
            </>
          ) : (
            "Ask a data steward to add what's missing to the semantic layer."
          )}
        </p>
      )}
    </Notice>
  );
}

// ------------------------------------------------------------------ failing

interface ErrorKind {
  icon: LucideIcon;
  title: string;
  /** Added under the server's message when it doesn't already say what to do. */
  hint: string;
  /** Asking the same question again can help. */
  retry: boolean;
}

const ERRORS: Record<string, ErrorKind> = {
  access_denied: {
    icon: Lock,
    title: "You don't have access to this data",
    hint: "Ask an administrator for access if you need it.",
    retry: false,
  },
  // the server's messages for these already say what to do
  too_slow: { icon: Clock, title: "The query took too long", hint: "", retry: true },
  unavailable: { icon: Unplug, title: "The data source isn't reachable", hint: "", retry: true },
  conflict: { icon: RefreshCw, title: "This conversation changed elsewhere", hint: "", retry: false },
};
const REFUSED: ErrorKind = {
  icon: AlertTriangle,
  title: "The query wasn't run",
  hint: "It didn't pass the safety checks. Try rephrasing, or a narrower question.",
  retry: true,
};
const GENERIC: ErrorKind = { icon: AlertTriangle, title: "The answer couldn't be completed", hint: "", retry: true };

export function errorKind(code: string | null | undefined): ErrorKind {
  if (!code) return GENERIC;
  if (code.startsWith("refused:")) return REFUSED;
  return ERRORS[code] ?? GENERIC;
}

/** A failed turn: what went wrong in the user's terms, and the one thing to do about it. */
export function ErrorState({
  turn,
  canAct,
  onRetry,
  onReload,
}: {
  turn: Turn;
  canAct: boolean;
  onRetry: () => void;
  onReload: () => void;
}) {
  const kind = errorKind(turn.error?.code);
  const message = turn.error?.message ?? turn.done?.message ?? "";
  return (
    <Notice icon={kind.icon} tone="danger" title={kind.title} role="alert">
      {message && message !== kind.title && <p>{message}</p>}
      {kind.hint && <p className="text-xs text-muted">{kind.hint}</p>}
      <div className="pt-1">
        {turn.error?.code === "conflict" ? (
          <Button size="sm" onClick={onReload} disabled={!canAct}>
            <RefreshCw aria-hidden className="size-3.5" /> Reload conversation
          </Button>
        ) : kind.retry ? (
          <Button size="sm" onClick={onRetry} disabled={!canAct}>
            <RotateCcw aria-hidden className="size-3.5" /> Retry
          </Button>
        ) : null}
      </div>
    </Notice>
  );
}

// ------------------------------------------------------------------ partial answers

/** What is missing from an answer that is only partly there. */
export function PartialNotice({ turn }: { turn: Turn }) {
  if (turn.phase === "stopped") {
    const got = turn.result ? "the rows below" : turn.query ? "the query below" : null;
    return (
      <Notice icon={Info} tone="warning" title="Stopped before the answer was written">
        <p className="text-xs text-muted">
          {got ? `You stopped it; ${got} arrived first.` : "You stopped it before anything arrived."} Retry to get the full
          answer.
        </p>
      </Notice>
    );
  }
  if (turn.answer?.fallback) {
    return (
      <p className="flex items-center gap-1.5 text-xs text-muted">
        <Info aria-hidden className="size-3.5" />
        A plain summary of the numbers: the written answer couldn't be produced this time.
      </p>
    );
  }
  return null;
}

/** A question that matched no rows: say so plainly instead of an empty table. */
export function NoRows() {
  return (
    <Notice icon={SearchX} tone="accent" title="No rows matched">
      <p className="text-xs text-muted">Nothing in the data fits this question. Check the period and the filters.</p>
    </Notice>
  );
}
