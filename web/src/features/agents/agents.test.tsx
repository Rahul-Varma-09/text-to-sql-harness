import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { expectAccessible } from "../../test/axe";
import { answer, type FakeAskBackend } from "../../test/askBackend";
import { testConfig } from "../../test/config";
import { boardTask } from "../../test/governanceBackend";
import { installAskBackend, installAuthBackend, renderApp } from "../../test/render";
import type { AskEvent } from "../chat/types";
import { foldAgentStep, planItems, timeline, turnsTaken, type AgentStepEvent } from "./api";

const step = (kind: AgentStepEvent["kind"], extra: Partial<AgentStepEvent> = {}): AgentStepEvent => ({
  type: "agent_step",
  task_id: "t-1",
  kind,
  text: "",
  tool: null,
  decision: null,
  max_steps: 0,
  ...extra,
});

const STARTED = step("started", { max_steps: 6 });
const PLAN_1 = step("plan", { text: "Measure shipments by channel." });
const CALL_1 = step("tool", { tool: "query.ask", decision: "allowed" });
const PLAN_2 = step("plan", { text: "Split the drop by channel." });
const CALL_2 = step("tool", { tool: "insights.explain_change", decision: "denied" });

const OPENING: AskEvent[] = [
  { type: "session", session_id: "s-1", turn: 1, resumed: false },
  { type: "status", stage: "route", message: "Reading the question" },
  { type: "lane", route: "L3", reason: "a why question", clarification: "" },
  { type: "status", stage: "investigate", message: "Investigating" },
  STARTED,
  { type: "status", stage: "investigate", message: PLAN_1.text },
  PLAN_1,
  CALL_1,
];

const FINISHED: AskEvent[] = [
  ...OPENING,
  { type: "status", stage: "investigate", message: PLAN_2.text },
  PLAN_2,
  CALL_2,
  step("stopped", { text: "Stopped: used all its steps." }),
  {
    type: "investigation",
    task_id: "t-1",
    steps: 2,
    partial: true,
    stopped: "used all its steps",
    tools: ["query.ask", "insights.explain_change"],
    input_tokens: 9000,
    output_tokens: 400,
    failed_tools: ["insights.explain_change"],
  },
  { type: "answer", answer: answer("Probably the web channel.", { skill: "root-cause-analysis@1.0.0" }) },
  { type: "done", outcome: "answered", session_id: "s-1", turn: 1, elapsed_ms: 9000, message: "" },
];

async function openChat(): Promise<{ backend: FakeAskBackend; user: ReturnType<typeof userEvent.setup> }> {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("asha@example.in", "x".repeat(12), ["analyst"]));
  const backend = installAskBackend(testConfig);
  renderApp(testConfig, testConfig.uiRoutes.chat);
  await screen.findByRole("heading", { name: "Chat" });
  return { backend, user: userEvent.setup() };
}

async function ask(user: ReturnType<typeof userEvent.setup>, question: string) {
  await user.type(screen.getByRole("textbox", { name: "Ask a question" }), question);
  await user.click(screen.getByRole("button", { name: "Send" }));
}

describe("the agent's steps", () => {
  it("folds the stream into a run and its plan", () => {
    let run = foldAgentStep(null, STARTED);
    for (const s of [PLAN_1, CALL_1, PLAN_2, CALL_2]) run = foldAgentStep(run, s);
    expect(run.max_steps).toBe(6);
    expect(turnsTaken(run.steps)).toBe(2);
    expect(planItems(run.steps)).toEqual([
      { kind: "plan", text: PLAN_1.text, calls: [{ tool: "query.ask", decision: "allowed" }] },
      { kind: "plan", text: PLAN_2.text, calls: [{ tool: "insights.explain_change", decision: "denied" }] },
    ]);
  });

  it("orders a task's notes and calls by time, a note before its call", () => {
    const task = boardTask("t-1", {
      notes: [
        { at: "2026-12-04T09:00:00Z", kind: "plan", text: "first", data: {} },
        { at: "2026-12-04T09:00:02Z", kind: "plan", text: "second", data: {} },
      ],
      steps: [
        { at: "2026-12-04T09:00:00Z", tool: "query.ask", decision: "allowed", reason: "ok" },
        { at: "2026-12-04T09:00:03Z", tool: "insights.explain_change", decision: "allowed", reason: "ok" },
      ],
    });
    expect(timeline(task).map((e) => (e.kind === "note" ? e.note.text : e.step.tool))).toEqual([
      "first",
      "query.ask",
      "second",
      "insights.explain_change",
    ]);
  });
});

describe("chat: the L3 progress view", () => {
  it("shows the plan live, step by step against the budget", async () => {
    const { backend, user } = await openChat();
    backend.next({ kind: "hang", events: OPENING });
    await ask(user, "why did shipments drop");
    const progress = await screen.findByRole("region", { name: "Investigation progress" });
    expect(within(progress).getByText("Step 1 of 6")).toBeInTheDocument();
    expect(within(progress).getByRole("meter", { name: "Steps used" })).toHaveAttribute("aria-valuenow", String(1 / 6));
    const plan = within(progress).getByRole("list", { name: "Plan" });
    expect(within(plan).getByText(PLAN_1.text)).toBeInTheDocument();
    expect(within(plan).getByText("query.ask")).toBeInTheDocument();
    expect(within(plan).getByText("allowed")).toBeInTheDocument();
    // the plan isn't repeated in the stage list: there it is one "Investigating" step
    const log = screen.getByRole("log", { name: "Conversation" });
    expect(within(log).getAllByText(PLAN_1.text)).toHaveLength(1);
    await expectAccessible(progress);
    await user.click(screen.getByRole("button", { name: "Stop" }));
  });

  it("ends with the agent-plan block, and its trace on request", async () => {
    const { backend, user } = await openChat();
    backend.traces.set("t-1", {
      task: boardTask("t-1", {
        status: "succeeded",
        notes: [
          { at: "2026-12-04T09:00:00Z", kind: "plan", text: PLAN_1.text, data: {} },
          { at: "2026-12-04T09:00:05Z", kind: "delegated", text: "Delegated to agent.analyst: split by city", data: {} },
        ],
        steps: [{ at: "2026-12-04T09:00:01Z", tool: "query.ask", decision: "allowed", reason: "ok" }],
      }),
      children: [
        boardTask("t-2", {
          parent_task_id: "t-1",
          depth: 1,
          status: "succeeded",
          notes: [{ at: "2026-12-04T09:00:06Z", kind: "plan", text: "Split by city.", data: {} }],
          steps: [{ at: "2026-12-04T09:00:07Z", tool: "insights.explain_change", decision: "denied", reason: "not allowed for this role" }],
        }),
      ],
    });
    backend.next({ kind: "stream", events: FINISHED });
    await ask(user, "why did shipments drop");
    const block = await screen.findByRole("region", { name: "How this was investigated" });
    expect(screen.queryByRole("region", { name: "Investigation progress" })).not.toBeInTheDocument(); // the block took over
    expect(within(block).getByText("Investigated in 2 steps of 6")).toBeInTheDocument();
    expect(within(block).getByText("stopped early")).toBeInTheDocument();
    expect(within(block).getByText("It stopped early: used all its steps.")).toBeInTheDocument();
    const tools = within(block).getByRole("list", { name: "Tools used" });
    expect(within(tools).getByText(/a call failed or was refused/)).toBeInTheDocument();
    expect(within(block).getByText(/9,400 tokens/)).toBeInTheDocument();

    await user.click(within(block).getByRole("button", { name: "Show the trace" }));
    const task = await within(block).findByRole("region", { name: "Task agent.analyst" });
    expect(within(task).getByText("Delegated to agent.analyst: split by city")).toBeInTheDocument();
    const child = within(block).getByRole("region", { name: "Delegated task agent.analyst" });
    expect(within(child).getByText("not allowed for this role")).toBeInTheDocument();
    expect(within(child).getByText("denied")).toBeInTheDocument();
    await expectAccessible(block);
  });

  it("says so when the trace is gone from the board", async () => {
    const { backend, user } = await openChat();
    backend.next({ kind: "stream", events: FINISHED });
    await ask(user, "why did shipments drop");
    const block = await screen.findByRole("region", { name: "How this was investigated" });
    await user.click(within(block).getByRole("button", { name: "Show the trace" }));
    expect(await within(block).findByRole("alert")).toHaveTextContent("no task t-1 on the board");
  });
});
