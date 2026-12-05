import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { expectAccessible } from "../../test/axe";
import { testConfig } from "../../test/config";
import { approval, LAYA_REVIEW } from "../../test/governanceBackend";
import { installAuthBackend, installGovernanceBackend, renderApp } from "../../test/render";

const PASSWORD = "correct horse battery";

function signedIn(roles: string[]) {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("ravi@example.in", PASSWORD, roles as never));
  return installGovernanceBackend(testConfig);
}

async function open(tool = "notify.send") {
  const table = await screen.findByRole("table", { name: "Waiting" });
  await userEvent.setup().click(await within(table).findByRole("button", { name: tool }));
  return screen.findByRole("region", { name: "Held call" });
}

describe("approvals inbox", () => {
  it("lists held calls with who asked, for whom and Laya's verdict", async () => {
    const backend = signedIn(["approver"]);
    backend.approvals = [approval("a1", { verdict: LAYA_REVIEW }), approval("a2", { tool: "ticket.create" })];
    renderApp(testConfig, "/approvals");
    const table = await screen.findByRole("table", { name: "Waiting" });
    await within(table).findByRole("button", { name: "ticket.create" });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    expect(within(rows[0] as HTMLElement).getByText("analyst (agent)")).toBeInTheDocument();
    expect(within(rows[0] as HTMLElement).getByText("for u-asha")).toBeInTheDocument();
    expect(within(rows[0] as HTMLElement).getByText("Laya: hold for a look")).toBeInTheDocument();
    expect(within(rows[1] as HTMLElement).getByText("No verdict")).toBeInTheDocument();
  });

  it("shows the arguments and the verdict's reasons", async () => {
    const backend = signedIn(["approver"]);
    backend.approvals = [approval("a1", { verdict: LAYA_REVIEW })];
    renderApp(testConfig, "/approvals");
    const detail = await open();
    expect(within(detail).getByLabelText("Arguments")).toHaveTextContent('"channel": "ops"');
    const verdict = within(detail).getByRole("region", { name: "Verdict" });
    expect(within(verdict).getByText("external side effect")).toBeInTheDocument();
    expect(within(verdict).getByText(/external-message, min-sample · v1@abc123/)).toBeInTheDocument();
    expect(within(verdict).getByText("A verdict is advice; the decision is yours.")).toBeInTheDocument();
  });

  it("approves with a note; the call runs and leaves the inbox", async () => {
    const backend = signedIn(["approver"]);
    backend.approvals = [approval("a1")];
    renderApp(testConfig, "/approvals");
    const detail = await open();
    const user = userEvent.setup();
    await user.type(within(detail).getByLabelText(/Note or reason/), "fine to send");
    await user.click(within(detail).getByRole("button", { name: "Approve and run" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Approved: notify.send. It ran.");
    expect(backend.decisions).toEqual([{ id: "a1", verb: "approve", body: { note: "fine to send" } }]);
    expect(await screen.findByText("Nothing waiting for you")).toBeInTheDocument();
  });

  it("says so when the approved call didn't complete", async () => {
    const backend = signedIn(["approver"]);
    backend.approvals = [approval("a1")];
    backend.runOutcome = { status: "failed", message: "the token can't be used any more" };
    renderApp(testConfig, "/approvals");
    const detail = await open();
    await userEvent.setup().click(within(detail).getByRole("button", { name: "Approve and run" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Approved: notify.send. It didn't complete: the token can't be used any more",
    );
  });

  it("needs a reason to reject", async () => {
    const backend = signedIn(["approver"]);
    backend.approvals = [approval("a1")];
    renderApp(testConfig, "/approvals");
    const detail = await open();
    const reject = within(detail).getByRole("button", { name: "Reject" });
    expect(reject).toBeDisabled();
    const user = userEvent.setup();
    await user.type(within(detail).getByLabelText(/Note or reason/), "wrong channel");
    await user.click(reject);
    expect(await screen.findByRole("status")).toHaveTextContent("Rejected: notify.send.");
    expect(backend.decisions[0]).toEqual({ id: "a1", verb: "reject", body: { reason: "wrong channel" } });
  });

  it("shows the server's reason when a decision is refused", async () => {
    const backend = signedIn(["approver"]);
    backend.approvals = [approval("a1")];
    renderApp(testConfig, "/approvals");
    const detail = await open();
    backend.approvals = backend.approvals.map((a) => ({ ...a, status: "rejected" }));  // someone else was first
    await userEvent.setup().click(within(detail).getByRole("button", { name: "Approve and run" }));
    expect(await within(detail).findByRole("alert")).toHaveTextContent("approval 'a1' is already rejected");
  });

  it("is empty when nothing waits, and is accessible", async () => {
    signedIn(["approver"]);
    const { container } = renderApp(testConfig, "/approvals");
    expect(await screen.findByText("Nothing waiting for you")).toBeInTheDocument();
    await expectAccessible(container);
  });

  it("is only for approvers and admins", async () => {
    signedIn(["viewer"]);
    renderApp(testConfig, "/approvals");
    expect(await screen.findByText("You don't have access")).toBeInTheDocument();
  });
});
