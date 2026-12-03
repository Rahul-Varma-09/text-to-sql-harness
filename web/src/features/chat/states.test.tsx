/**
 * P4.5 state snapshots: every way a turn can end short of a full answer, rendered through the
 * whole chat page from a scripted stream. A snapshot is an outline of what a user (or a screen
 * reader) gets: roles, labels and text, not markup, so styling changes don't churn it.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { answer, answered, conversation, type FakeAskBackend, type Script } from "../../test/askBackend";
import { testConfig } from "../../test/config";
import { installAskBackend, installAuthBackend, renderApp } from "../../test/render";
import { expectAccessible } from "../../test/axe";
import { errorKind } from "./states";
import type { AskEvent, Outcome, Route, Stage } from "./types";

const OUTLINED = "[role], button, a, h1, h2, h3, h4, p, li, th, td, figcaption, canvas, summary";

/** What a user perceives of an element: one line per landmark, control or piece of text. */
export function outline(root: Element): string {
  const lines: string[] = [];
  for (const el of root.querySelectorAll(OUTLINED)) {
    const role = el.getAttribute("role") ?? el.tagName.toLowerCase();
    const label = el.getAttribute("aria-label");
    const ownText = [...el.childNodes]
      .map((n) => (n.nodeType === Node.TEXT_NODE ? n.textContent : (n as Element).matches?.(OUTLINED) ? "" : n.textContent))
      .join("")
      .replace(/\s+/g, " ")
      .trim();
    const text = label ?? ownText;
    const state = [el.hasAttribute("disabled") && "disabled", el.getAttribute("aria-pressed") === "true" && "pressed"]
      .filter(Boolean)
      .join(",");
    if (text || label) lines.push(`${role}${state ? ` (${state})` : ""}: ${text}`);
  }
  return lines.join("\n");
}

async function chat(seed: (b: FakeAskBackend) => void = () => {}) {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("asha@example.in", "x".repeat(12), ["viewer"]));
  const backend = installAskBackend(testConfig);
  seed(backend);
  renderApp(testConfig, testConfig.uiRoutes.chat);
  await screen.findByRole("heading", { name: "Chat" });
  return { backend, user: userEvent.setup() };
}

const log = () => screen.getByRole("log", { name: "Conversation" });

/** Ask once with ``script`` and wait until ``ready`` is on screen; the turn's outline. */
async function turnAfter(script: Script, ready: string | RegExp): Promise<string> {
  const { backend, user } = await chat();
  backend.next(script);
  await user.type(screen.getByRole("textbox", { name: "Ask a question" }), "the question");
  await user.click(screen.getByRole("button", { name: "Send" }));
  await within(log()).findAllByText(ready);
  await expectAccessible(log()); // every state passes axe too (P4.6)
  return outline(log());
}

const opening = (route: Route, clarification = ""): AskEvent[] => [
  { type: "session", session_id: "s-1", turn: 1, resumed: false },
  { type: "status", stage: "route", message: "Reading the question" },
  { type: "lane", route, reason: "because", clarification },
];
const closed = (outcome: Outcome, message: string): AskEvent => ({
  type: "done",
  outcome,
  session_id: "s-1",
  turn: 1,
  elapsed_ms: 400,
  message,
});

function abstained(outcome: Outcome, route: Route, message: string, clarification = ""): Script {
  return { kind: "stream", events: [...opening(route, clarification), closed(outcome, message)] };
}

function failed(stage: Stage, code: string, message: string): Script {
  return {
    kind: "stream",
    events: [
      ...opening("L1"),
      { type: "status", stage, message: "Working" },
      { type: "error", stage, code, message },
      closed("failed", message),
    ],
  };
}

// each runs axe over the conversation: slower than the unit tier's 1 s per test
describe("state snapshots", { timeout: 10_000 }, () => {
  it("empty: a first question invited", async () => {
    await chat();
    expect(outline(log())).toMatchSnapshot();
  });

  it("loading: the steps so far, live", async () => {
    const out = await turnAfter({ kind: "hang", events: answered("s-1", 1).slice(0, 4) }, "Working out the query");
    expect(out).toMatchSnapshot();
    await userEvent.setup().click(screen.getByRole("button", { name: "Stop" }));
  });

  it.each([
    ["clarify", abstained("clarify", "clarify", "", "Which measure do you mean: orders or revenue?"), "I need a little more detail"],
    ["out_of_scope", abstained("out_of_scope", "out_of_scope", "I can only answer questions about your company's data."), "That's outside what I can answer"],
    ["refused", abstained("refused", "refused", "That request tries to get around access rules."), "I can't help with that"],
    ["not_available", abstained("not_available", "L2", "This needs individual records; that kind of question is answered from a later release."), "Not available yet"],
    ["cannot_answer", abstained("cannot_answer", "L1", "No metric for support tickets in the semantic layer."), "The data can't answer this yet"],
  ] as const)("abstain, %s: what happened and what to do next", async (_, script, title) => {
    expect(await turnAfter(script, title)).toMatchSnapshot();
  });

  it.each([
    ["unavailable", failed("execute", "unavailable", "The data source isn't reachable right now. Try again shortly."), "The data source isn't reachable"],
    ["access_denied", failed("execute", "access_denied", "You don't have access to the data this question needs."), "You don't have access to this data"],
    ["too_slow", failed("execute", "too_slow", "The query took too long. Try a shorter period or fewer groups."), "The query took too long"],
    ["conflict", failed("query", "conflict", "This conversation changed elsewhere (another tab?). Reload it and ask again."), "This conversation changed elsewhere"],
    ["refused:too_costly", failed("validate", "refused:too_costly", "This query would read more data than allowed."), "The query wasn't run"],
    ["a dropped connection", { kind: "drop", events: answered("s-1", 1).slice(0, 3) } as Script, "The answer couldn't be completed"],
  ] as const)("error, %s: in the user's terms, with the one useful action", async (_, script, title) => {
    expect(await turnAfter(script, title)).toMatchSnapshot();
  });

  it("partial, stopped after the rows arrived: says what's missing", async () => {
    const { backend, user } = await chat();
    backend.next({ kind: "hang", events: answered("s-1", 1).slice(0, 7) }); // up to the result
    await user.type(screen.getByRole("textbox", { name: "Ask a question" }), "the question");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await within(log()).findByRole("table");
    await user.click(screen.getByRole("button", { name: "Stop" }));
    await within(log()).findByText("Stopped before the answer was written");
    expect(outline(log())).toMatchSnapshot();
  });

  it("partial, a template answer: marked as a plain summary", async () => {
    const events = answered("s-1", 1).map((e) =>
      e.type === "answer" ? { ...e, answer: answer("Pune leads revenue.", { fallback: true }) } : e,
    );
    expect(await turnAfter({ kind: "stream", events }, /A plain summary of the numbers/)).toMatchSnapshot();
  });

  it("no rows: said plainly, no empty table or chart", async () => {
    const events = answered("s-1", 1).map((e) => (e.type === "result" ? { ...e, rows: [] } : e));
    const out = await turnAfter({ kind: "stream", events }, "No rows matched");
    expect(out).toMatchSnapshot();
    expect(within(log()).queryByRole("table")).not.toBeInTheDocument();
    expect(within(log()).queryByRole("img")).not.toBeInTheDocument();
  });
});

describe("error actions", () => {
  it.each([
    ["unavailable", true],
    ["too_slow", true],
    ["refused:too_costly", true],
    ["failed", true],
    [null, true],
    ["access_denied", false], // asking again won't grant access
    ["conflict", false], // reload instead
  ] as const)("%s offers a retry: %s", (code, retry) => {
    expect(errorKind(code).retry).toBe(retry);
  });

  it("a conflict reloads the conversation instead of retrying", async () => {
    const { backend, user } = await chat((b) => b.conversations.push(conversation("s-1", ["the question"])));
    backend.next(failed("query", "conflict", "This conversation changed elsewhere (another tab?). Reload it and ask again."));
    await user.type(screen.getByRole("textbox", { name: "Ask a question" }), "the question");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await user.click(await within(log()).findByRole("button", { name: "Reload conversation" }));
    expect(await within(log()).findByText("Answer to the question")).toBeInTheDocument(); // reopened
    expect(within(log()).queryByRole("button", { name: "Retry" })).not.toBeInTheDocument();
  });

  it("a retry after a failure asks again in place", async () => {
    const { backend, user } = await chat();
    backend.next(failed("execute", "unavailable", "The data source isn't reachable right now."), {
      kind: "stream",
      events: answered("s-1", 1),
    });
    await user.type(screen.getByRole("textbox", { name: "Ask a question" }), "revenue by city");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await user.click(await within(log()).findByRole("button", { name: "Retry" }));
    await within(log()).findByText("Pune leads revenue.");
    await waitFor(() => expect(within(log()).queryByRole("alert")).not.toBeInTheDocument());
  });
});
