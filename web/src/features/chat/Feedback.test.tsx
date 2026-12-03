import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { answered, conversation, type FakeAskBackend } from "../../test/askBackend";
import { testConfig } from "../../test/config";
import { installAskBackend, installAuthBackend, renderApp } from "../../test/render";
import { feedbackRequest } from "./Feedback";

async function chatWithAnswer(seed: (b: FakeAskBackend) => void = () => {}, search = "") {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("asha@example.in", "x".repeat(12), ["viewer"]));
  const backend = installAskBackend(testConfig);
  seed(backend);
  renderApp(testConfig, `${testConfig.uiRoutes.chat}${search}`);
  await screen.findByRole("heading", { name: "Chat" });
  const user = userEvent.setup();
  if (!search) {
    backend.next({ kind: "stream", events: answered("s-1", 1) });
    await user.type(screen.getByRole("textbox", { name: "Ask a question" }), "revenue by city");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await screen.findByText("Pune leads revenue.");
  }
  return { backend, user };
}

const panel = () => screen.getByRole("group", { name: "Feedback on this answer" });

describe("the feedback payload", () => {
  it.each([
    [["up"], { rating: "up" }],
    [["up", "ignored"], { rating: "up" }], // a correction goes with a thumbs down only
    [["down"], { rating: "down" }],
    [["down", "   "], { rating: "down" }],
    [["down", "  count trips, not shipments \n"], { rating: "down", correction: "count trips, not shipments" }],
  ] as const)("%j is sent as %j", (args, expected) => {
    expect(feedbackRequest(...(args as unknown as [ "up" | "down", string? ]))).toEqual(expected);
  });
});

describe("feedback on an answer", () => {
  it("sends a thumbs up for that turn of that conversation", async () => {
    const { backend, user } = await chatWithAnswer();
    await user.click(within(panel()).getByRole("button", { name: "Good answer" }));
    expect(await within(panel()).findByRole("status")).toHaveTextContent("Thanks for the feedback");
    expect(within(panel()).getByRole("button", { name: "Good answer" })).toHaveAttribute("aria-pressed", "true");
    expect(backend.feedback).toEqual([{ sessionId: "s-1", turn: 1, body: { rating: "up" } }]);
  });

  it("asks what was wrong with a thumbs down and sends the note", async () => {
    const { backend, user } = await chatWithAnswer();
    await user.click(within(panel()).getByRole("button", { name: "Bad answer" }));
    expect(backend.feedback).toEqual([]); // nothing sent until the note is done
    await user.type(within(panel()).getByLabelText(/What should the answer have been/), "count trips, not shipments");
    await user.click(within(panel()).getByRole("button", { name: "Send feedback" }));
    await within(panel()).findByRole("status");
    expect(backend.feedback).toEqual([
      { sessionId: "s-1", turn: 1, body: { rating: "down", correction: "count trips, not shipments" } },
    ]);
    expect(within(panel()).getByRole("button", { name: "Bad answer" })).toHaveAttribute("aria-pressed", "true");
    expect(within(panel()).queryByRole("textbox")).not.toBeInTheDocument();
  });

  it("can be cancelled, and changed later (the latest counts)", async () => {
    const { backend, user } = await chatWithAnswer();
    await user.click(within(panel()).getByRole("button", { name: "Bad answer" }));
    await user.click(within(panel()).getByRole("button", { name: "Cancel" }));
    expect(within(panel()).queryByRole("textbox")).not.toBeInTheDocument();
    await user.click(within(panel()).getByRole("button", { name: "Good answer" }));
    await user.click(within(panel()).getByRole("button", { name: "Bad answer" }));
    await user.click(within(panel()).getByRole("button", { name: "Send feedback" }));
    await waitFor(() => expect(backend.feedback.map((f) => f.body)).toEqual([{ rating: "up" }, { rating: "down" }]));
  });

  it("says when it couldn't be sent, and keeps the note to try again", async () => {
    const { backend, user } = await chatWithAnswer((b) => {
      b.feedbackError = { status: 409, detail: "turn 1 is still being answered" };
    });
    await user.click(within(panel()).getByRole("button", { name: "Bad answer" }));
    await user.type(within(panel()).getByRole("textbox"), "wrong period");
    await user.click(within(panel()).getByRole("button", { name: "Send feedback" }));
    expect(await within(panel()).findByRole("alert")).toHaveTextContent("turn 1 is still being answered");
    expect(within(panel()).getByRole("textbox")).toHaveValue("wrong period");
    await user.click(within(panel()).getByRole("button", { name: "Send feedback" }));
    await waitFor(() => expect(backend.feedback).toHaveLength(1));
  });

  it("isn't offered on a stopped answer (the API hasn't closed that turn)", async () => {
    const auth = installAuthBackend(testConfig);
    auth.signIn(auth.addUser("asha@example.in", "x".repeat(12), ["viewer"]));
    const backend = installAskBackend(testConfig);
    renderApp(testConfig, testConfig.uiRoutes.chat);
    const user = userEvent.setup();
    backend.next({ kind: "hang", events: answered("s-1", 1).slice(0, 3) });
    await user.type(await screen.findByRole("textbox", { name: "Ask a question" }), "revenue by city");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await user.click(await screen.findByRole("button", { name: "Stop" }));
    await screen.findByText("Stopped before the answer was written");
    expect(screen.queryByRole("group", { name: "Feedback on this answer" })).not.toBeInTheDocument();
  });

  it("shows the rating a reopened answer already has", async () => {
    const rated = conversation("c-1", ["revenue by city"]);
    const past = { ...rated, turns: rated.turns.map((t) => ({ ...t, rating: "down" as const, correction: "count trips" })) };
    await chatWithAnswer((b) => b.conversations.push(past), "?session=c-1");
    await screen.findByText("Answer to revenue by city");
    expect(within(panel()).getByRole("button", { name: "Bad answer" })).toHaveAttribute("aria-pressed", "true");
    expect(within(panel()).getByRole("status")).toHaveTextContent("Thanks for the feedback");
  });
});
