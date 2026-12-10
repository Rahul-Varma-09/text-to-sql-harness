/**
 * Chat (P4.1): ask a question, watch the answer stream in stage by stage, stop it, retry it.
 * The answer itself is a list of blocks (P4.2: narrative, chart, table, query) drawn through
 * the block registry, so new kinds of answer plug in without changing this page.
 *
 * Conversations (P4.3): the open one is ``?session=<id>`` in the URL, so a reload, a link or
 * the history list reopens it, with each earlier turn shown as it was answered (replayed from
 * what the memory log kept). Coming back to the page without one reopens the conversation the
 * user had open last. The latest answer offers its suggested follow-ups as chips.
 */
import { useQueryClient } from "@tanstack/react-query";
import {
  ArrowUp,
  Check,
  CircleDashed,
  CornerDownRight,
  Loader2,
  MessageSquare,
  MessageSquarePlus,
  RotateCcw,
  Sparkles,
  Square,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import { useLocation, useSearchParams } from "react-router";

import { useAuth } from "../../auth";
import { useConfig } from "../../config";
import { Alert, Badge, Button, EmptyState, Loading, PageHeader, formatCount, useWideScreen } from "../../ui";
import { AgentProgress } from "../agents/AgentProgress";
import { AnswerBlocks, BlocksProvider, blocksFor, defaultBlocks } from "./blocks";
import { Feedback } from "./Feedback";
import { HISTORY_KEY, History, SESSION_PARAM, ago } from "./History";
import { rememberConversation, rememberedConversation } from "./lastConversation";
import { AbstainState, ErrorState, PartialNotice } from "./states";
import type { Turn } from "./useChat";
import { useChat } from "./useChat";

const stepCount = (n: number) => `${n} ${n === 1 ? "step" : "steps"}`;

function seconds(ms: number, locale: string): string {
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(ms / 1000);
}

function age(seconds: number): string {
  if (seconds < 60) return "less than a minute old";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min old`;
  return `${Math.round(minutes / 60)} h old`;
}

/** The stages a turn went through. An L3 turn's plan steps show in its progress view and
 * agent-plan block instead, so here it is one "Investigating" stage. */
function shownSteps(turn: Turn): Turn["steps"] {
  if (!turn.agent) return turn.steps;
  return turn.steps.filter((step, i) => step.stage !== "investigate" || turn.steps.findIndex((s) => s.stage === "investigate") === i);
}

function Steps({ turn }: { turn: Turn }) {
  const config = useConfig();
  const shown = shownSteps(turn);
  const steps = (
    <ol className="space-y-1">
      {shown.map((step, index) => (
        <li key={`${step.stage}-${index}`} className="flex items-center gap-2 text-xs text-muted">
          {step.finished ? (
            <Check aria-hidden className="size-3.5 text-success" />
          ) : (
            <Loader2 aria-hidden className="size-3.5 animate-spin text-accent" />
          )}
          <span className={step.finished ? "" : "text-fg"}>{step.message}</span>
        </li>
      ))}
    </ol>
  );
  if (turn.phase === "streaming") {
    return shown.length ? steps : (
      <p className="flex items-center gap-2 text-xs text-muted">
        <CircleDashed aria-hidden className="size-3.5 animate-spin" /> Sending your question…
      </p>
    );
  }
  if (!shown.length) return null;
  const summary = turn.done
    ? `${turn.done.outcome === "answered" ? "Answered" : "Finished"} in ${seconds(turn.done.elapsed_ms, config.ui.defaultLocale)} s · ${stepCount(shown.length)}`
    : stepCount(shown.length);
  return (
    <details className="text-xs text-subtle">
      <summary className="cursor-pointer select-none hover:text-muted">{summary}</summary>
      <div className="mt-2">{steps}</div>
    </details>
  );
}

/** A turn from an earlier visit kept without its stream: the summary the memory log has
 * (headline, rows, the query). Turns kept with it replay as an ``AssistantTurn``. */
function RestoredTurn({
  turn,
  sessionId,
  onAskAgain,
  canAsk,
}: {
  turn: Turn;
  sessionId: string | null;
  onAskAgain: () => void;
  canAsk: boolean;
}) {
  const config = useConfig();
  const stored = turn.restored;
  const blocks = useMemo(() => blocksFor(turn), [turn]);
  if (!stored) return null;
  return (
    <div className="space-y-3 rounded-lg border border-border bg-surface p-4 shadow-xs">
      <p className="text-xs text-subtle">Earlier · {ago(stored.asked_at, config.ui.defaultLocale)}</p>
      {stored.status === "answered" ? (
        <>
          {stored.headline && <p className="text-base font-semibold leading-snug text-fg">{stored.headline}</p>}
          {stored.rows !== null && (
            <p className="text-xs text-muted">
              {formatCount(stored.rows, config.ui.defaultLocale)} {stored.rows === 1 ? "row" : "rows"}
            </p>
          )}
        </>
      ) : (
        <p className="text-sm text-muted">
          {stored.status === "open" ? "This question was interrupted before it was answered." : "This question wasn't answered."}
        </p>
      )}
      <AnswerBlocks blocks={blocks} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Button size="sm" onClick={onAskAgain} disabled={!canAsk}>
          <RotateCcw aria-hidden className="size-3.5" /> Ask again
        </Button>
        {sessionId && stored.status !== "open" && (
          <Feedback sessionId={sessionId} turn={stored.number} initial={stored.rating} />
        )}
      </div>
    </div>
  );
}

function FollowUps({ items, onAsk, disabled }: { items: readonly string[]; onAsk: (q: string) => void; disabled: boolean }) {
  if (!items.length) return null;
  return (
    <div role="group" aria-label="Suggested follow-ups" className="flex flex-wrap items-center gap-2">
      <Sparkles aria-hidden className="size-3.5 text-subtle" />
      {items.map((item) => (
        <button
          key={item}
          type="button"
          disabled={disabled}
          onClick={() => onAsk(item)}
          className="rounded-full border border-border-strong bg-surface px-3 py-1 text-xs text-fg hover:bg-surface-muted disabled:opacity-50"
        >
          {item}
        </button>
      ))}
    </div>
  );
}

function AssistantTurn({
  turn,
  sessionId,
  onRetry,
  onReload,
  canRetry,
}: {
  turn: Turn;
  sessionId: string | null;
  onRetry: () => void;
  /** Reload the conversation (after it changed elsewhere). */
  onReload: () => void;
  canRetry: boolean;
}) {
  const blocks = useMemo(() => blocksFor(turn), [turn]);
  const followUp = turn.lane?.route === "L0" && turn.query?.via === "merged";
  return (
    <div className="space-y-3 rounded-lg border border-border bg-surface p-4 shadow-xs">
      <Steps turn={turn} />
      {/* while an L3 investigation runs (or after it stopped without an answer): its plan, live */}
      {turn.agent && !turn.investigation && <AgentProgress run={turn.agent} live={turn.phase === "streaming"} />}
      {followUp && (
        <p className="flex items-center gap-1.5 text-xs text-muted">
          <CornerDownRight aria-hidden className="size-3.5" />
          Building on your previous question{turn.query?.changes.length ? `: ${turn.query.changes.join("; ")}` : ""}
        </p>
      )}
      <AbstainState turn={turn} />
      <PartialNotice turn={turn} />
      <AnswerBlocks blocks={blocks} />
      {turn.cache && (
        <p className="text-xs text-muted">
          <Badge>from cache, {age(turn.cache.age_s)}</Badge>
        </p>
      )}
      {turn.phase === "failed" && <ErrorState turn={turn} canAct={canRetry} onRetry={onRetry} onReload={onReload} />}
      {turn.phase === "stopped" && (
        <Button size="sm" onClick={onRetry} disabled={!canRetry}>
          <RotateCcw aria-hidden className="size-3.5" /> Retry
        </Button>
      )}
      {/* only a turn the API closed (done) can be rated; a stopped one is still open there */}
      {sessionId && turn.done && turn.number !== null && (
        <Feedback sessionId={sessionId} turn={turn.number} initial={turn.restored?.rating ?? null} />
      )}
    </div>
  );
}

function Composer({
  streaming,
  disabled = false,
  onAsk,
  onStop,
}: {
  streaming: boolean;
  /** No question can be sent (a conversation is loading). */
  disabled?: boolean;
  onAsk: (question: string) => void;
  onStop: () => void;
}) {
  const [text, setText] = useState("");
  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    if (streaming || disabled || !text.trim()) return;
    onAsk(text);
    setText("");
  };
  const onKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      submit();
    }
  };
  return (
    <form
      onSubmit={submit}
      className="sticky bottom-0 flex items-end gap-2 rounded-lg border border-border-strong bg-surface p-2 shadow-sm"
    >
      <label htmlFor="chat-question" className="sr-only">
        Ask a question
      </label>
      <textarea
        id="chat-question"
        rows={1}
        value={text}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={onKeyDown}
        placeholder="Ask about your data"
        className="max-h-40 min-h-8 flex-1 resize-none bg-transparent px-2 py-1.5 text-sm text-fg placeholder:text-subtle focus:outline-none"
      />
      {streaming ? (
        <Button type="button" onClick={onStop}>
          <Square aria-hidden className="size-3.5" /> Stop
        </Button>
      ) : (
        <Button type="submit" variant="primary" disabled={disabled || !text.trim()}>
          <ArrowUp aria-hidden className="size-4" /> Send
        </Button>
      )}
    </form>
  );
}

export function ChatPage() {
  const chat = useChat();
  const registries = useMemo(() => defaultBlocks(), []);
  const queries = useQueryClient();
  const { pathname } = useLocation();
  const [params, setParams] = useSearchParams();
  const wanted = params.get(SESSION_PARAM);
  const end = useRef<HTMLDivElement>(null);
  const { turns, sessionId, opening } = chat.state;
  const last = turns.at(-1);
  const scrollKey = last ? `${last.id}:${last.steps.length}:${last.phase}:${last.answer ? 1 : 0}` : "";
  const loading = opening.status === "loading";
  const { open } = chat;
  const userId = useAuth().me?.subject_id;

  // back on the page with no conversation named: reopen the one open last
  useEffect(() => {
    const last = wanted ? null : rememberedConversation(userId);
    if (last) setParams((current) => new URLSearchParams({ ...Object.fromEntries(current), [SESSION_PARAM]: last }), { replace: true });
    // only on arrival: later, an empty URL means the user started over
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [userId]);

  // remember the open conversation; forget one that can't be opened
  useEffect(() => {
    if (sessionId && opening.status === "idle") rememberConversation(userId, sessionId);
    if (opening.status === "failed" && rememberedConversation(userId) === opening.sessionId) {
      rememberConversation(userId, null);
    }
  }, [sessionId, opening, userId]);

  // the URL names the conversation to show: open it when the URL changes to one that isn't
  // open (a history link, a reload, a pasted link), never just because the open one was
  // dropped (New conversation clears the state a moment before it clears the URL)
  const acted = useRef<string | null>(null);
  useEffect(() => {
    if (wanted === acted.current) return;
    acted.current = wanted;
    if (wanted && wanted !== sessionId) open(wanted);
  }, [wanted, sessionId, open]);

  // a new conversation got its id from the first answer: put it in the URL
  useEffect(() => {
    if (sessionId && opening.status === "idle") {
      setParams(
        (current) => {
          if (current.get(SESSION_PARAM) === sessionId) return current;
          const next = new URLSearchParams(current);
          next.set(SESSION_PARAM, sessionId);
          return next;
        },
        { replace: true },
      );
    }
  }, [sessionId, opening.status, setParams]);

  // a finished turn changes the history (a new conversation, a new last question)
  const finished = last && !last.restored && last.phase !== "streaming" ? last.id + last.phase : "";
  useEffect(() => {
    if (finished) void queries.invalidateQueries({ queryKey: HISTORY_KEY });
  }, [finished, queries]);

  useEffect(() => {
    end.current?.scrollIntoView?.({ block: "end", behavior: "smooth" });
  }, [scrollKey]);

  const startOver = () => {
    rememberConversation(userId, null);
    chat.newConversation();
    setParams((current) => {
      const next = new URLSearchParams(current);
      next.delete(SESSION_PARAM);
      return next;
    });
  };
  const busy = chat.streaming || loading;
  const suggestions = last?.phase === "done" ? (last.answer?.follow_ups ?? []) : [];
  const history = <History current={sessionId} path={pathname} />;
  const wide = useWideScreen(); // the history panel sits beside the chat, or above it

  return (
    <BlocksProvider value={registries}>
      <div className="mx-auto grid w-full max-w-6xl gap-6 lg:grid-cols-[minmax(0,1fr)_15rem]">
        <section className="flex min-h-[calc(100vh-8rem)] min-w-0 flex-col gap-4">
          <PageHeader
            title="Chat"
            description="Ask questions about your data in your own words; follow-ups build on the last answer."
            actions={
              <Button onClick={startOver} disabled={!turns.length && !wanted}>
                <MessageSquarePlus aria-hidden className="size-4" /> New conversation
              </Button>
            }
          />
          {!wide && (
            <details className="rounded-md border border-border p-2">
              <summary className="cursor-pointer text-sm text-muted">Past conversations</summary>
              <div className="mt-2">{history}</div>
            </details>
          )}
          <div role="log" aria-label="Conversation" aria-live="polite" aria-busy={loading} className="flex-1 space-y-5">
            {loading && <Loading>Opening the conversation…</Loading>}
            {opening.status === "failed" && (
              <Alert>
                {opening.message}{" "}
                <button type="button" onClick={startOver} className="font-medium underline">
                  Start a new conversation
                </button>
              </Alert>
            )}
            {turns.length === 0 && opening.status === "idle" && (
              <EmptyState icon={MessageSquare} title="Ask your first question">
                Try “How many orders did we get last month?” or “Shipments by delivery status”.
              </EmptyState>
            )}
            {!loading &&
              turns.map((turn) => (
                <div key={turn.id} className="space-y-2">
                  <div className="flex justify-end">
                    <p className="max-w-[80%] whitespace-pre-wrap rounded-lg bg-accent-soft px-3 py-2 text-sm text-fg">
                      {turn.question}
                    </p>
                  </div>
                  {turn.restored && !turn.done ? (
                    <RestoredTurn turn={turn} sessionId={sessionId} onAskAgain={() => chat.ask(turn.question)} canAsk={!busy} />
                  ) : (
                    <AssistantTurn
                      turn={turn}
                      sessionId={sessionId}
                      onRetry={() => chat.retry(turn.id)}
                      onReload={() => sessionId && chat.open(sessionId)}
                      canRetry={!busy}
                    />
                  )}
                </div>
              ))}
            {!loading && <FollowUps items={suggestions} onAsk={chat.ask} disabled={busy} />}
            <div ref={end} />
          </div>
          <Composer streaming={chat.streaming} disabled={loading} onAsk={chat.ask} onStop={chat.stop} />
        </section>
        {wide && <div className="sticky top-20 self-start">{history}</div>}
      </div>
    </BlocksProvider>
  );
}
