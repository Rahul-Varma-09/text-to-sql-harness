import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { answer, answered, conversation, type FakeAskBackend } from "../../test/askBackend";
import { testConfig } from "../../test/config";
import { installAskBackend, installAuthBackend, renderApp } from "../../test/render";
import { ago } from "./History";
import type { AskEvent } from "./types";

type User = ReturnType<typeof userEvent.setup>;

async function openChat(search = "", seed: (backend: FakeAskBackend) => void = () => {}) {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("asha@example.in", "x".repeat(12), ["viewer"]));
  const backend = installAskBackend(testConfig);
  seed(backend);
  const view = renderApp(testConfig, `${testConfig.uiRoutes.chat}${search}`);
  await screen.findByRole("heading", { name: "Chat" });
  return { backend, router: view.router, user: userEvent.setup() };
}

const log = () => screen.getByRole("log", { name: "Conversation" });
const historyNav = () => screen.getAllByRole("navigation", { name: "Conversation history" })[0] as HTMLElement;
const sessionIn = (router: { state: { location: { search: string } } }) =>
  new URLSearchParams(router.state.location.search).get("session");

async function ask(user: User, question: string) {
  await user.type(screen.getByRole("textbox", { name: "Ask a question" }), question);
  await user.click(screen.getByRole("button", { name: "Send" }));
}

const PAST = conversation("c-1", ["revenue by city", "now by segment"]);
const OLDER = conversation("c-0", ["orders last month"]);

describe("a conversation in the URL", () => {
  it("is restored on load: its turns as summaries, its query, marked current in the history", async () => {
    await openChat("?session=c-1", (b) => b.conversations.push(PAST, OLDER));
    expect(await within(log()).findByText("Answer to revenue by city")).toBeInTheDocument();
    expect(within(log()).getByText("Answer to now by segment")).toBeInTheDocument();
    expect(within(log()).getByText("revenue by city")).toBeInTheDocument(); // the question
    expect(within(log()).getAllByText(/^Earlier ·/)).toHaveLength(2);
    expect(within(log()).getAllByText("2 rows")).toHaveLength(2);
    expect(within(log()).getAllByText("Show query")).toHaveLength(2);
    const current = await within(historyNav()).findByRole("link", { current: "page" });
    expect(current).toHaveTextContent("revenue by city");
  });

  it("continues where it left off: the next question carries its session", async () => {
    const { backend, user } = await openChat("?session=c-1", (b) => b.conversations.push(PAST));
    await within(log()).findByText("Answer to now by segment");
    backend.next({ kind: "stream", events: answered("c-1", 3, "Pune again.") });
    await ask(user, "only Pune");
    await within(log()).findByText("Pune again.");
    expect(backend.requests).toEqual([{ question: "only Pune", session_id: "c-1" }]);
  });

  it("can ask an earlier question again in the same conversation", async () => {
    const { backend, user } = await openChat("?session=c-1", (b) => b.conversations.push(PAST));
    await within(log()).findByText("Answer to revenue by city");
    backend.next({ kind: "stream", events: answered("c-1", 3, "Fresh numbers.") });
    await user.click(within(log()).getAllByRole("button", { name: "Ask again" })[0] as HTMLElement);
    await within(log()).findByText("Fresh numbers.");
    expect(backend.requests).toEqual([{ question: "revenue by city", session_id: "c-1" }]);
  });

  it("says what went wrong when it can't be opened, and offers a fresh start", async () => {
    const { router, user } = await openChat("?session=missing");
    expect(await screen.findByRole("alert")).toHaveTextContent("That conversation doesn't exist.");
    await user.click(screen.getByRole("button", { name: "Start a new conversation" }));
    await waitFor(() => expect(sessionIn(router)).toBeNull());
    expect(screen.getByText("Ask your first question")).toBeInTheDocument();
  });

  it("refuses another user's conversation", async () => {
    await openChat("?session=someone-elses");
    expect(await screen.findByRole("alert")).toHaveTextContent("That conversation belongs to someone else.");
  });
});

describe("the history list", () => {
  it("opens a past conversation in place", async () => {
    const { router, user } = await openChat("", (b) => b.conversations.push(PAST, OLDER));
    await user.click(await within(historyNav()).findByRole("link", { name: /orders last month/ }));
    expect(await within(log()).findByText("Answer to orders last month")).toBeInTheDocument();
    expect(sessionIn(router)).toBe("c-0");
    expect(within(historyNav()).getByRole("link", { name: /orders last month/ })).toHaveAttribute("aria-current", "page");
  });

  it("shows how many questions and when", async () => {
    await openChat("", (b) => b.conversations.push(PAST));
    const link = await within(historyNav()).findByRole("link", { name: /revenue by city/ });
    expect(link).toHaveTextContent("2 questions ·");
  });

  it("invites a first conversation when there are none", async () => {
    await openChat();
    expect(await within(historyNav()).findByText("Your conversations will appear here.")).toBeInTheDocument();
  });

  it("puts a new conversation in the URL and refreshes the list when it is answered", async () => {
    const { backend, router, user } = await openChat();
    await waitFor(() => expect(backend.historyRequests).toBe(1));
    backend.next({ kind: "stream", events: answered("s-9", 1) });
    await ask(user, "revenue by city");
    await within(log()).findByText("Pune leads revenue.");
    await waitFor(() => expect(sessionIn(router)).toBe("s-9"));
    await waitFor(() => expect(backend.historyRequests).toBe(2));
  });
});

/** A stored conversation whose turns kept what was streamed: it reopens exactly as answered. */
function kept(sessionId: string, events: (turn: number) => AskEvent[] = (turn) => answered(sessionId, turn)) {
  const c = conversation(sessionId, ["revenue by city", "now by segment"]);
  return { ...c, turns: c.turns.map((t) => ({ ...t, transcript: events(t.number) })) };
}

describe("a conversation kept with its streams", () => {
  it("reopens exactly as it was answered: narrative, rows, steps", async () => {
    await openChat("?session=k-1", (b) => b.conversations.push(kept("k-1")));
    expect(await within(log()).findAllByText("Pune leads revenue.")).not.toHaveLength(0);
    expect(within(log()).queryByText(/^Earlier ·/)).not.toBeInTheDocument(); // not a summary
    expect(within(log()).getAllByText(/^Answered in 1\.2 s · 3 steps$/)).toHaveLength(2);
    expect(within(log()).getAllByRole("cell", { name: "Pune" })).toHaveLength(2); // the rows themselves
  });

  it("offers the last answer's follow-ups again", async () => {
    const events = (turn: number) =>
      answered("k-2", turn).map((e) =>
        e.type === "answer" ? { ...e, answer: answer("Pune leads revenue.", { follow_ups: ["Only Mumbai"] }) } : e,
      );
    await openChat("?session=k-2", (b) => b.conversations.push(kept("k-2", events)));
    const chips = await screen.findByRole("group", { name: "Suggested follow-ups" });
    expect(within(chips).getByRole("button", { name: "Only Mumbai" })).toBeInTheDocument();
  });

  it("comes back when the user returns to the chat page", async () => {
    const { backend, router, user } = await openChat();
    backend.next({ kind: "stream", events: answered("k-3", 1) });
    await ask(user, "revenue by city");
    await waitFor(() => expect(sessionIn(router)).toBe("k-3"));
    backend.conversations.push(kept("k-3"));
    await router.navigate(testConfig.uiRoutes.catalog);
    await waitFor(() => expect(screen.queryByRole("log", { name: "Conversation" })).not.toBeInTheDocument()); // left the page
    await router.navigate(testConfig.uiRoutes.chat);
    await waitFor(() => expect(sessionIn(router)).toBe("k-3"));
    expect(await within(log()).findByText("now by segment")).toBeInTheDocument(); // reopened from the log
  });

  it("is forgotten after starting a new conversation", async () => {
    const { backend, router, user } = await openChat();
    backend.next({ kind: "stream", events: answered("k-4", 1) });
    await ask(user, "revenue by city");
    await waitFor(() => expect(sessionIn(router)).toBe("k-4"));
    await user.click(screen.getByRole("button", { name: "New conversation" }));
    await router.navigate(testConfig.uiRoutes.catalog);
    await waitFor(() => expect(screen.queryByRole("log", { name: "Conversation" })).not.toBeInTheDocument());
    await router.navigate(testConfig.uiRoutes.chat);
    expect(await screen.findByText("Ask your first question")).toBeInTheDocument();
    expect(sessionIn(router)).toBeNull();
  });
});

describe("follow-up suggestions", () => {
  const withFollowUps = (): AskEvent[] =>
    answered("s-1", 1).map((e) =>
      e.type === "answer" ? { ...e, answer: answer("Pune leads revenue.", { follow_ups: ["Now by month", "Only Mumbai"] }) } : e,
    );

  it("appear under the latest answer and ask in the same conversation", async () => {
    const { backend, user } = await openChat();
    backend.next({ kind: "stream", events: withFollowUps() }, { kind: "hang", events: answered("s-1", 2).slice(0, 2) });
    await ask(user, "revenue by city");
    const chips = await screen.findByRole("group", { name: "Suggested follow-ups" });
    await user.click(within(chips).getByRole("button", { name: "Only Mumbai" }));
    await waitFor(() => expect(backend.requests[1]).toEqual({ question: "Only Mumbai", session_id: "s-1" }));
    // the new turn is the latest now, still streaming: no suggestions while it runs
    expect(screen.queryByRole("group", { name: "Suggested follow-ups" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Stop" }));
  });

  it("are not offered for a conversation kept as summaries (no stream to replay)", async () => {
    await openChat("?session=c-1", (b) => b.conversations.push(PAST));
    await within(log()).findByText("Answer to now by segment");
    expect(screen.queryByRole("group", { name: "Suggested follow-ups" })).not.toBeInTheDocument();
  });
});

describe("relative times", () => {
  const now = new Date("2026-12-03T12:00:00Z");
  it.each([
    ["2026-12-03T11:59:30Z", "now"],
    ["2026-12-03T11:00:00Z", "1 hour ago"],
    ["2026-12-02T12:00:00Z", "yesterday"],
    ["2026-11-19T12:00:00Z", "2 weeks ago"],
  ])("%s reads %s", (iso, expected) => {
    expect(ago(iso, "en-IN", now)).toBe(expected);
  });
});
