/**
 * A conversation in the browser: its turns, folded from the ask stream's events as they
 * arrive. One question streams at a time.
 *
 * - **stop** aborts the request; the turn shows what had arrived and can be retried (the API
 *   closes the abandoned turn when the next question comes).
 * - **retry** asks a stopped or failed turn's question again, in its place.
 * - **new conversation** forgets the session; the next question starts a new one.
 * - **open** loads a past conversation (P4.3) and the next question continues it, so
 *   follow-ups build on its last answer. Each turn is replayed from the events the memory log
 *   kept of its stream, so it shows exactly as it did; a turn kept without them (older ones,
 *   or one left mid-way) comes back as a summary: headline, rows, query.
 */
import { useCallback, useEffect, useReducer, useRef } from "react";

import { ApiError, useApi } from "../../api";
import { useConfig } from "../../config";
import { errorText, subPath } from "../../ui";
import { foldAgentStep, type AgentRun } from "../agents/api";
import type { ForecastBlockData } from "../forecasts/api";
import { transportFor } from "./stream";
import type {
  Answer,
  AskEvent,
  CacheEvent,
  DoneEvent,
  InvestigationEvent,
  LaneEvent,
  Conversation,
  QueryEvent,
  ResultEvent,
  Stage,
  StoredTurn,
} from "./types";

export type TurnPhase = "streaming" | "done" | "stopped" | "failed";

export interface StageStep {
  readonly stage: Stage;
  readonly message: string;
  readonly finished: boolean;
}

export interface TurnError {
  readonly message: string;
  readonly code: string | null;
  readonly stage: Stage | null;
}

export interface Turn {
  /** This browser's id for the turn (stable across a retry). */
  readonly id: string;
  readonly question: string;
  readonly phase: TurnPhase;
  /** The API's number for the turn in the conversation, once known. */
  readonly number: number | null;
  readonly steps: readonly StageStep[];
  readonly lane: LaneEvent | null;
  readonly query: QueryEvent | null;
  readonly cache: CacheEvent | null;
  readonly result: ResultEvent | null;
  readonly answer: Answer | null;
  readonly forecast: ForecastBlockData | null;
  /** An L3 turn's investigation: the Analyst's task, steps, tools (P9.4). */
  readonly investigation: InvestigationEvent | null;
  /** An L3 turn's live steps from the task board, as they arrive (P9.9). */
  readonly agent: AgentRun | null;
  readonly error: TurnError | null;
  readonly done: DoneEvent | null;
  /** Set for a turn from an earlier visit: what the memory log kept of it. */
  readonly restored: StoredTurn | null;
}

/** Opening a past conversation: none in progress, loading one, or it failed. */
export type Opening =
  | { readonly status: "idle" }
  | { readonly status: "loading"; readonly sessionId: string }
  | { readonly status: "failed"; readonly sessionId: string; readonly message: string };

export interface ChatState {
  readonly sessionId: string | null;
  readonly turns: readonly Turn[];
  readonly opening: Opening;
}

type Action =
  | { type: "start"; id: string; question: string }
  | { type: "event"; id: string; event: AskEvent }
  | { type: "stop"; id: string }
  | { type: "fail"; id: string; message: string }
  | { type: "reset" }
  | { type: "opening"; sessionId: string }
  | { type: "opened"; conversation: Conversation }
  | { type: "open_failed"; sessionId: string; message: string };

const finishSteps = (steps: readonly StageStep[]) => steps.map((s) => ({ ...s, finished: true }));

function blankTurn(id: string, question: string): Turn {
  return {
    id,
    question,
    phase: "streaming",
    number: null,
    steps: [],
    lane: null,
    query: null,
    cache: null,
    result: null,
    answer: null,
    forecast: null,
    investigation: null,
    agent: null,
    error: null,
    done: null,
    restored: null,
  };
}

/** A stored turn as a turn of this page: replayed from its transcript when the log kept
 * one, otherwise finished with the summary the log kept. */
export function restoredTurn(sessionId: string, stored: StoredTurn): Turn {
  const turn = blankTurn(`${sessionId}#${stored.number}`, stored.question);
  const transcript = stored.transcript ?? [];
  if (transcript.some((event) => event.type === "done")) {
    const replayed = transcript.reduce(apply, turn);
    return { ...replayed, number: stored.number, steps: finishSteps(replayed.steps), restored: stored };
  }
  return {
    ...turn,
    number: stored.number,
    phase: stored.status === "answered" ? "done" : "failed",
    query: stored.ir ? { type: "query", ir: stored.ir, via: stored.via ?? "generated", changes: stored.changes } : null,
    restored: stored,
  };
}

function apply(turn: Turn, event: AskEvent): Turn {
  switch (event.type) {
    case "session":
      return { ...turn, number: event.turn };
    case "status":
      return {
        ...turn,
        steps: [...finishSteps(turn.steps), { stage: event.stage, message: event.message, finished: false }],
      };
    case "lane":
      return { ...turn, lane: event };
    case "query":
      return { ...turn, query: event };
    case "cache":
      return { ...turn, cache: event };
    case "result":
      return { ...turn, result: event };
    case "answer":
      return { ...turn, answer: event.answer };
    case "forecast":
      return { ...turn, forecast: event.forecast };
    case "investigation":
      return { ...turn, investigation: event };
    case "agent_step":
      return { ...turn, agent: foldAgentStep(turn.agent, event) };
    case "error":
      return { ...turn, error: { message: event.message, code: event.code, stage: event.stage } };
    case "done":
      return {
        ...turn,
        done: event,
        steps: finishSteps(turn.steps),
        phase: event.outcome === "failed" ? "failed" : "done",
      };
  }
}

export function chatReducer(state: ChatState, action: Action): ChatState {
  const update = (id: string, change: (turn: Turn) => Turn): ChatState => ({
    ...state,
    turns: state.turns.map((t) => (t.id === id ? change(t) : t)),
  });
  switch (action.type) {
    case "start": {
      const fresh = blankTurn(action.id, action.question);
      const exists = state.turns.some((t) => t.id === action.id);
      return exists ? update(action.id, () => fresh) : { ...state, turns: [...state.turns, fresh] };
    }
    case "event": {
      const next = update(action.id, (t) => apply(t, action.event));
      return action.event.type === "session" ? { ...next, sessionId: action.event.session_id } : next;
    }
    case "stop":
      return update(action.id, (t) =>
        t.phase === "streaming" ? { ...t, phase: "stopped", steps: finishSteps(t.steps) } : t,
      );
    case "fail":
      return update(action.id, (t) =>
        t.phase === "streaming"
          ? { ...t, phase: "failed", steps: finishSteps(t.steps), error: { message: action.message, code: null, stage: null } }
          : t,
      );
    case "reset":
      return EMPTY;
    case "opening":
      return { ...state, opening: { status: "loading", sessionId: action.sessionId } };
    case "opened": {
      const { session_id: id, turns } = action.conversation;
      return { sessionId: id, turns: turns.map((t) => restoredTurn(id, t)), opening: IDLE };
    }
    case "open_failed":
      // only the latest request counts: an older one finishing late changes nothing
      return state.opening.status === "loading" && state.opening.sessionId === action.sessionId
        ? { ...state, opening: { status: "failed", sessionId: action.sessionId, message: action.message } }
        : state;
  }
}

const IDLE: Opening = { status: "idle" };
const EMPTY: ChatState = { sessionId: null, turns: [], opening: IDLE };

let counter = 0;
const newId = () => `turn-${Date.now().toString(36)}-${(counter += 1)}`;

export interface Chat {
  readonly state: ChatState;
  readonly streaming: boolean;
  ask(question: string): void;
  stop(): void;
  retry(turnId: string): void;
  newConversation(): void;
  /** Load a past conversation and continue it. */
  open(sessionId: string): void;
}

export function useChat(): Chat {
  const api = useApi();
  const config = useConfig();
  const [state, dispatch] = useReducer(chatReducer, EMPTY);
  const running = useRef<{ id: string; controller: AbortController } | null>(null);
  const session = useRef<string | null>(null);
  useEffect(() => {
    session.current = state.sessionId; // read when the next question is sent
  }, [state.sessionId]);
  const transport = transportFor(config);

  const run = useCallback(
    (id: string, question: string) => {
      if (running.current) return;
      const controller = new AbortController();
      running.current = { id, controller };
      dispatch({ type: "start", id, question });
      const request = session.current ? { question, session_id: session.current } : { question };
      void (async () => {
        try {
          for await (const event of transport(api, request, controller.signal)) {
            dispatch({ type: "event", id, event });
          }
        } catch (error) {
          if (controller.signal.aborted) dispatch({ type: "stop", id });
          else dispatch({ type: "fail", id, message: messageOf(error) });
        } finally {
          if (controller.signal.aborted) dispatch({ type: "stop", id });
          if (running.current?.id === id) running.current = null;
        }
      })();
    },
    [api, transport],
  );

  useEffect(() => () => running.current?.controller.abort(), []); // leaving the page stops it

  const ask = useCallback((question: string) => {
    const text = question.trim();
    if (text) run(newId(), text);
  }, [run]);

  const stop = useCallback(() => running.current?.controller.abort(), []);

  const retry = useCallback(
    (turnId: string) => {
      const turn = state.turns.find((t) => t.id === turnId);
      if (turn && (turn.phase === "stopped" || turn.phase === "failed")) run(turnId, turn.question);
    },
    [run, state.turns],
  );

  const newConversation = useCallback(() => {
    running.current?.controller.abort();
    running.current = null;
    dispatch({ type: "reset" });
  }, []);

  const latestOpen = useRef<string | null>(null);
  const open = useCallback(
    (sessionId: string) => {
      running.current?.controller.abort();
      running.current = null;
      latestOpen.current = sessionId;
      dispatch({ type: "opening", sessionId });
      void api.getJson<Conversation>("sessions", subPath(sessionId)).then(
        (conversation) => {
          if (latestOpen.current === sessionId) dispatch({ type: "opened", conversation });
        },
        (error: unknown) =>
          dispatch({ type: "open_failed", sessionId, message: openMessage(error) }),
      );
    },
    [api],
  );

  const streaming = state.turns.some((t) => t.phase === "streaming");
  return { state, streaming, ask, stop, retry, newConversation, open };
}

/** FastAPI's answer when no route matches, unlike a 404 the ask route itself gives (an unknown session). */
const NO_ROUTE = "Not Found";

function openMessage(error: unknown): string {
  if (error instanceof ApiError && error.status === 404) return "That conversation doesn't exist.";
  if (error instanceof ApiError && error.status === 403) return "That conversation belongs to someone else.";
  return errorText(error) ?? "The conversation couldn't be loaded.";
}

function messageOf(error: unknown): string {
  if (error instanceof Error && error.name === "StreamError") return error.message;
  if (error instanceof ApiError && error.status === 404 && errorText(error) === NO_ROUTE) {
    return "This server can't answer questions: it has no ask endpoint. The API is probably running older code; restart it and try again.";
  }
  return errorText(error) ?? "The answer couldn't be loaded.";
}
