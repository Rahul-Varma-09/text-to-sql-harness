import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { expectAccessible } from "../../test/axe";
import { testConfig } from "../../test/config";
import { boardTask, token } from "../../test/governanceBackend";
import { installAuthBackend, installGovernanceBackend, renderApp } from "../../test/render";

const PASSWORD = "correct horse battery";

function asAdmin() {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("root@example.in", PASSWORD, ["admin"]));
  return installGovernanceBackend(testConfig);
}

async function tab(name: string) {
  await userEvent.setup().click(await screen.findByRole("tab", { name }));
}

describe("admin: tokens and the kill switch", () => {
  it("lists tokens with their state and revokes one", async () => {
    const backend = asAdmin();
    backend.tokens = [
      token("t-1"),
      token("t-2", { principal: "agent:analyst", depth: 1, lineage: ["t-1"], issued_by: "user:u-asha" }),
      token("t-3", { state: "expired" }),
    ];
    renderApp(testConfig, "/admin");
    await tab("Tokens");
    const table = await screen.findByRole("table", { name: "Tool tokens" });
    expect(within(table).getByText("delegated 1×")).toBeInTheDocument();
    expect(within(table).getByText("expired")).toBeInTheDocument();
    expect(within(table).getAllByRole("button", { name: /^Revoke/ })).toHaveLength(2); // active ones only
    await userEvent.setup().click(within(table).getByRole("button", { name: "Revoke u-asha's token t-1" }));
    expect(await within(table).findAllByText("revoked")).toHaveLength(2); // its child too
    expect(within(table).queryAllByRole("button", { name: /^Revoke/ })).toHaveLength(0);
  });

  it("engages the kill switch only with a reason and a confirmation", async () => {
    const backend = asAdmin();
    backend.tokens = [token("t-1")];
    renderApp(testConfig, "/admin");
    await tab("Tokens");
    const form = await screen.findByRole("form", { name: "Engage the kill switch" });
    const engage = within(form).getByRole("button", { name: "Engage" });
    expect(engage).toBeDisabled();
    const user = userEvent.setup();
    await user.type(within(form).getByLabelText("Reason"), "runaway agent");
    await user.click(engage);
    expect(backend.killReasons).toEqual([]); // not yet: it asks first
    await user.click(within(form).getByRole("button", { name: "Confirm: stop every token" }));
    expect(await screen.findByText(/Engaged: tokens issued up to/)).toBeInTheDocument();
    expect(backend.killReasons).toEqual(["runaway agent"]);
    expect(await screen.findByText("killed")).toBeInTheDocument();
  });
});

describe("admin: policy", () => {
  it("shows the version, the rules and who sees sensitive fields", async () => {
    asAdmin();
    renderApp(testConfig, "/admin");
    await tab("Policy");
    expect(await screen.findByText("v1@883822ce6cff")).toBeInTheDocument();
    const rules = screen.getByRole("table", { name: "Rules" });
    const narrow = within(rules).getByText("agents-search-narrowly").closest("tr");
    if (!narrow) throw new Error("rule row missing");
    expect(within(narrow).getByText("deny")).toBeInTheDocument();
    expect(within(narrow).getByText("at least 21")).toBeInTheDocument();
    expect(within(narrow).getByText("kinds: agent")).toBeInTheDocument();
    const clear = screen.getByRole("table", { name: "Clear rules" });
    expect(within(clear).getByText(/columns\[\]\.top_values/)).toBeInTheDocument();
  });
});

describe("admin: audit", () => {
  it("searches by action and subject", async () => {
    const backend = asAdmin();
    backend.audit = [
      { entry_id: "e1", at: "2026-12-04T09:00:00Z", actor: "agent:analyst", action: "governance.tool.held", subject: "notify.send", details: { args_digest: "abc" }, note: "" },
      { entry_id: "e2", at: "2026-12-04T09:01:00Z", actor: "user:u-ravi", action: "governance.approval.rejected", subject: "approval-1", details: {}, note: "wrong channel" },
    ];
    renderApp(testConfig, "/admin");
    await tab("Audit");
    const table = await screen.findByRole("table", { name: "Audit entries" });
    expect(await within(table).findByText("governance.tool.held")).toBeInTheDocument();
    const form = screen.getByRole("form", { name: "Search the audit trail" });
    const user = userEvent.setup();
    await user.type(within(form).getByLabelText(/Action starts with/), "governance.approval");
    await user.click(within(form).getByRole("button", { name: "Search" }));
    expect(await within(table).findByText("wrong channel")).toBeInTheDocument();
    expect(within(table).queryByText("governance.tool.held")).not.toBeInTheDocument();
    expect(backend.auditRequests.at(-1)?.get("action")).toBe("governance.approval");
  });
});

describe("admin: task monitor", () => {
  it("shows the board live: a snapshot, then each change", async () => {
    const backend = asAdmin();
    backend.tasks = [boardTask("task-1")];
    renderApp(testConfig, "/admin");
    await tab("Tasks");
    expect(await screen.findByText("Live")).toBeInTheDocument();
    const table = screen.getByRole("table", { name: "Tasks" });
    expect(within(table).getByText("1/8")).toBeInTheDocument();
    expect(within(table).getByText("1. find the week revenue fell")).toBeInTheDocument();
    act(() =>
      backend.stream.send(
        boardTask("task-1", {
          status: "succeeded",
          steps: [
            { at: "2026-12-04T09:00:00Z", tool: "query.ask", decision: "allowed", reason: "ok" },
            { at: "2026-12-04T09:01:00Z", tool: "notify.send", decision: "held", reason: "approval_required" },
          ],
          summary: "Revenue fell in week 47.",
        }),
      ),
    );
    expect(await within(table).findByText("2/8")).toBeInTheDocument();
    act(() => backend.stream.send(boardTask("task-2", { kind: "insights.sweep", runs_as: "service:scheduler" })));
    expect(await within(table).findByText("insights.sweep")).toBeInTheDocument();
  });

  it("filters and shows a task's notes and tool calls", async () => {
    const backend = asAdmin();
    backend.tasks = [
      boardTask("task-1", { status: "failed", error: "the task ran past its deadline", finished_at: "2026-12-04T09:05:00Z" }),
      boardTask("task-2", { kind: "insights.sweep" }),
    ];
    renderApp(testConfig, "/admin");
    await tab("Tasks");
    const table = await screen.findByRole("table", { name: "Tasks" });
    const user = userEvent.setup();
    await user.click(screen.getByRole("radio", { name: "Active" }));
    expect(within(table).queryByRole("button", { name: "agent.analyst" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: "Finished" }));
    await user.click(within(table).getByRole("button", { name: "agent.analyst" }));
    const detail = screen.getByRole("region", { name: "Task detail" });
    expect(within(detail).getByRole("alert")).toHaveTextContent("the task ran past its deadline");
    const steps = within(detail).getByRole("region", { name: "Steps" });
    expect(within(steps).getByText("query.ask")).toBeInTheDocument();
    expect(within(steps).getByText("Steps (1 tool call, 8 steps allowed)")).toBeInTheDocument();
  });

  it("reconnects when the stream drops", async () => {
    const backend = asAdmin();
    backend.tasks = [boardTask("task-1")];
    const config = { ...testConfig, ui: { ...testConfig.ui, pollIntervalMs: 10 } };
    renderApp(config, "/admin");
    await tab("Tasks");
    expect(await screen.findByText("Live")).toBeInTheDocument();
    act(() => backend.stream.drop());
    expect(await screen.findByText("Connection lost; reconnecting")).toBeInTheDocument();
    expect(await screen.findByText("Live")).toBeInTheDocument();
    expect(backend.stream.opened).toBe(2);
  });

  it("is accessible", async () => {
    const backend = asAdmin();
    backend.tasks = [boardTask("task-1")];
    const { container } = renderApp(testConfig, "/admin");
    await tab("Tasks");
    await screen.findByText("Live");
    await expectAccessible(container);
  });
});
