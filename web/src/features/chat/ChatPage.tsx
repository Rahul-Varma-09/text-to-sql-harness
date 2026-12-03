/**
 * Chat (P4.1): ask a question, watch the answer stream in stage by stage, stop it, retry it.
 * The answer itself is a list of blocks (P4.2: narrative, chart, table, query) drawn through
 * the block registry, so new kinds of answer plug in without changing this page.
 */
import {
  ArrowUp,
  Check,
  CircleDashed,
  CornerDownRight,
  Loader2,
  MessageSquare,
  MessageSquarePlus,
  RotateCcw,
  Square,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent } from "react";

import { useConfig } from "../../config";
import { Alert, Badge, Button, EmptyState, PageHeader } from "../../ui";
import { AnswerBlocks, BlocksProvider, blocksFor, defaultBlocks } from "./blocks";
import type { Turn } from "./useChat";
import { useChat } from "./useChat";

const NO_ROWS_TONE = { clarify: "accent", out_of_scope: "accent", refused: "danger", not_available: "accent", cannot_answer: "accent" } as const;

function seconds(ms: number, locale: string): string {
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 1 }).format(ms / 1000);
}

function age(seconds: number): string {
  if (seconds < 60) return "less than a minute old";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min old`;
  return `${Math.round(minutes / 60)} h old`;
}

function Steps({ turn }: { turn: Turn }) {
  const config = useConfig();
  const steps = (
    <ol className="space-y-1">
      {turn.steps.map((step, index) => (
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
    return turn.steps.length ? steps : (
      <p className="flex items-center gap-2 text-xs text-muted">
        <CircleDashed aria-hidden className="size-3.5 animate-spin" /> Sending your question…
      </p>
    );
  }
  if (!turn.steps.length) return null;
  const summary = turn.done
    ? `${turn.done.outcome === "answered" ? "Answered" : "Finished"} in ${seconds(turn.done.elapsed_ms, config.ui.defaultLocale)} s · ${turn.steps.length} steps`
    : `${turn.steps.length} steps`;
  return (
    <details className="text-xs text-subtle">
      <summary className="cursor-pointer select-none hover:text-muted">{summary}</summary>
      <div className="mt-2">{steps}</div>
    </details>
  );
}

function AssistantTurn({ turn, onRetry, canRetry }: { turn: Turn; onRetry: () => void; canRetry: boolean }) {
  const blocks = useMemo(() => blocksFor(turn), [turn]);
  const outcome = turn.done?.outcome;
  const followUp = turn.lane?.route === "L0" && turn.query?.via === "merged";
  return (
    <div className="space-y-3 rounded-lg border border-border bg-surface p-4 shadow-xs">
      <Steps turn={turn} />
      {followUp && (
        <p className="flex items-center gap-1.5 text-xs text-muted">
          <CornerDownRight aria-hidden className="size-3.5" />
          Building on your previous question{turn.query?.changes.length ? `: ${turn.query.changes.join("; ")}` : ""}
        </p>
      )}
      {outcome === "clarify" && turn.lane?.clarification && (
        <p className="text-sm font-medium text-fg">{turn.lane.clarification}</p>
      )}
      {outcome && outcome !== "answered" && outcome !== "clarify" && outcome !== "failed" && turn.done?.message && (
        <Alert tone={NO_ROWS_TONE[outcome]} role="status">
          {turn.done.message}
        </Alert>
      )}
      <AnswerBlocks blocks={blocks} />
      {turn.cache && (
        <p className="text-xs text-muted">
          <Badge>from cache, {age(turn.cache.age_s)}</Badge>
        </p>
      )}
      {turn.phase === "failed" && (
        <Alert>{turn.error?.message ?? turn.done?.message ?? "The answer couldn't be completed."}</Alert>
      )}
      {turn.phase === "stopped" && <p className="text-xs text-muted">Stopped.</p>}
      {(turn.phase === "failed" || turn.phase === "stopped") && (
        <Button size="sm" onClick={onRetry} disabled={!canRetry}>
          <RotateCcw aria-hidden className="size-3.5" /> Retry
        </Button>
      )}
    </div>
  );
}

function Composer({
  streaming,
  onAsk,
  onStop,
}: {
  streaming: boolean;
  onAsk: (question: string) => void;
  onStop: () => void;
}) {
  const [text, setText] = useState("");
  const submit = (event?: FormEvent) => {
    event?.preventDefault();
    if (streaming || !text.trim()) return;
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
        placeholder="Ask about your data, e.g. revenue by city last month"
        className="max-h-40 min-h-8 flex-1 resize-none bg-transparent px-2 py-1.5 text-sm text-fg placeholder:text-subtle focus:outline-none"
      />
      {streaming ? (
        <Button type="button" onClick={onStop}>
          <Square aria-hidden className="size-3.5" /> Stop
        </Button>
      ) : (
        <Button type="submit" variant="primary" disabled={!text.trim()}>
          <ArrowUp aria-hidden className="size-4" /> Send
        </Button>
      )}
    </form>
  );
}

export function ChatPage() {
  const chat = useChat();
  const registries = useMemo(() => defaultBlocks(), []);
  const end = useRef<HTMLDivElement>(null);
  const { turns } = chat.state;
  const last = turns.at(-1);
  const scrollKey = last ? `${last.id}:${last.steps.length}:${last.phase}:${last.answer ? 1 : 0}` : "";

  useEffect(() => {
    end.current?.scrollIntoView?.({ block: "end", behavior: "smooth" });
  }, [scrollKey]);

  return (
    <BlocksProvider value={registries}>
    <section className="mx-auto flex min-h-[calc(100vh-8rem)] w-full max-w-4xl flex-col gap-4">
      <PageHeader
        title="Chat"
        description="Ask questions about your data in your own words; follow-ups build on the last answer."
        actions={
          <Button onClick={chat.newConversation} disabled={!turns.length}>
            <MessageSquarePlus aria-hidden className="size-4" /> New conversation
          </Button>
        }
      />
      <div role="log" aria-label="Conversation" aria-live="polite" className="flex-1 space-y-5">
        {turns.length === 0 && (
          <EmptyState icon={MessageSquare} title="Ask your first question">
            Try “How many orders did we get last month?” or “Shipments by delivery status”.
          </EmptyState>
        )}
        {turns.map((turn) => (
          <div key={turn.id} className="space-y-2">
            <div className="flex justify-end">
              <p className="max-w-[80%] whitespace-pre-wrap rounded-lg bg-accent-soft px-3 py-2 text-sm text-fg">
                {turn.question}
              </p>
            </div>
            <AssistantTurn turn={turn} onRetry={() => chat.retry(turn.id)} canRetry={!chat.streaming} />
          </div>
        ))}
        <div ref={end} />
      </div>
      <Composer streaming={chat.streaming} onAsk={chat.ask} onStop={chat.stop} />
    </section>
    </BlocksProvider>
  );
}
