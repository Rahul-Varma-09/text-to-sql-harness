import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { createApiClient } from "../../api";
import type { Role } from "../../auth";
import { expectAccessible } from "../../test/axe";
import { testConfig } from "../../test/config";
import { boardTask, TaskStream } from "../../test/governanceBackend";
import { installAuthBackend, renderApp } from "../../test/render";
import { server } from "../../test/server";
import type { BoardTask } from "../admin/api";
import type { AgentRoster } from "./roster";

const MIN = 60_000;
const ago = (minutes: number) => new Date(Date.now() - minutes * MIN).toISOString();

const ROSTER: AgentRoster = {
  max_concurrent: 8,
  interactive: "in_process",
  background: "in_process",
  board_size: 500,
  agents: [
    {
      kind: "agent.analyst",
      name: "Analyst",
      description: "Investigates why a business metric moved.",
      skill: "root-cause-analysis@1.0.0",
      tier: "frontier",
      tools: ["query.ask", "catalog.search"],
      delegates: [],
      budget: { max_steps: 12, max_input_tokens: 150000, max_output_tokens: 16000, tool_units: 40, deadline_s: 240 },
    },
    {
      kind: "agent.growth_advisor",
      name: "Growth Advisor",
      description: "Turns growth opportunities into tested suggestions.",
      skill: "growth-playbooks@1.0.0",
      tier: "frontier",
      tools: ["query.ask"],
      delegates: ["agent.analyst"],
      budget: { max_steps: 10, max_input_tokens: 120000, max_output_tokens: 16000, tool_units: 40, deadline_s: 240 },
    },
  ],
};

const TASKS: BoardTask[] = [
  boardTask("t-run", { status: "running", submitted_at: ago(5), started_at: ago(4), finished_at: null }),
  boardTask("t-ok", {
    status: "succeeded",
    submitted_at: ago(90),
    started_at: ago(89),
    finished_at: ago(87),
    summary: "Revenue fell because Pune orders halved.",
  }),
  boardTask("t-advice", {
    kind: "agent.growth_advisor",
    runs_as: "agent:growth_advisor",
    status: "failed",
    submitted_at: ago(60),
    started_at: ago(60),
    finished_at: ago(55),
    error: "deadline reached",
  }),
  boardTask("t-child", {
    status: "succeeded",
    parent_task_id: "t-advice",
    depth: 1,
    submitted_at: ago(59),
    started_at: ago(59),
    finished_at: ago(57),
  }),
];

function open(roles: Role[] = ["admin"]) {
  const api = createApiClient(testConfig);
  const stream = new TaskStream();
  server.use(
    http.get(`*${api.url("admin", "agents")}`, () => HttpResponse.json(ROSTER)),
    http.post(`*${api.url("admin", "tasks/stream")}`, () => new HttpResponse(stream.body(TASKS), { headers: { "Content-Type": "text/event-stream" } })),
  );
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("ada@example.in", "correct horse battery", roles));
  renderApp(testConfig, "/agents");
  return { user: userEvent.setup(), stream };
}

describe("agents page", () => {
  it("shows each agent's state and work, and the totals", async () => {
    open();
    const analyst = await screen.findByRole("article", { name: "Analyst" });
    expect(await within(analyst).findByText("Working · 1")).toBeInTheDocument();
    expect(within(analyst).getByText("root-cause-analysis@1.0.0")).toBeInTheDocument();
    const advisor = screen.getByRole("article", { name: "Growth Advisor" });
    expect(within(advisor).getByText("Idle")).toBeInTheDocument();
    expect(within(advisor).getByText(/delegates to Analyst/)).toBeInTheDocument();
    const summary = screen.getByRole("group", { name: "Summary" });
    expect(within(summary).getByText("Running now").parentElement).toHaveTextContent("Running now1");
    expect(within(summary).getByText("Failed").parentElement).toHaveTextContent("Failed1");
    expect(screen.getByText("Live")).toBeInTheDocument();
    await expectAccessible(document.body);
  });

  it("draws one lane per agent with a bar per task, overlapping ones stacked", async () => {
    open();
    const lane = await screen.findByRole("group", { name: "Analyst lane" });
    const bars = await within(lane).findAllByRole("button");
    expect(bars).toHaveLength(3);
    expect(within(lane).getByRole("button", { name: /Analyst task, running, since/ })).toBeInTheDocument();
    const advisorLane = screen.getByRole("group", { name: "Growth Advisor lane" });
    expect(within(advisorLane).getByRole("button", { name: /Growth Advisor task, failed/ })).toBeInTheDocument();
  });

  it("opens a task's detail with its steps and who it delegated to", async () => {
    const { user } = open();
    const advisorLane = await screen.findByRole("group", { name: "Growth Advisor lane" });
    await user.click(within(advisorLane).getByRole("button", { name: /failed/ }));
    const detail = screen.getByRole("region", { name: "Task detail" });
    expect(within(detail).getByText("deadline reached")).toBeInTheDocument();
    expect(within(detail).getByRole("list", { name: "Steps" })).toBeInTheDocument();
    await user.click(within(detail).getByRole("button", { name: "Analyst (succeeded)" }));
    expect(screen.getByRole("region", { name: "Task detail" })).toHaveTextContent("t-child");
    expect(screen.getByRole("region", { name: "Task detail" })).toHaveTextContent("Delegated by");
  });

  it("follows the board live and narrows the window", async () => {
    const { user, stream } = open();
    const lane = await screen.findByRole("group", { name: "Growth Advisor lane" });
    stream.send(boardTask("t-new", { kind: "agent.growth_advisor", status: "running", submitted_at: ago(1), started_at: ago(1) }));
    expect(await within(lane).findByRole("button", { name: /Growth Advisor task, running/ })).toBeInTheDocument();
    expect(within(screen.getByRole("article", { name: "Growth Advisor" })).getByText("Working · 1")).toBeInTheDocument();

    await user.click(within(screen.getByRole("radiogroup", { name: "Window" })).getByRole("radio", { name: "1 hour" }));
    const analyst = screen.getByRole("group", { name: "Analyst lane" });
    expect(within(analyst).getAllByRole("button")).toHaveLength(2); // the 90-minute-old task is out
  });

  it("is only in the navigation for admins", async () => {
    const auth = installAuthBackend(testConfig);
    auth.signIn(auth.addUser("asha@example.in", "correct horse battery", ["analyst"]));
    renderApp(testConfig, testConfig.uiRoutes.status);
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(within(nav).queryByRole("link", { name: "Agents" })).not.toBeInTheDocument();
  });
});
