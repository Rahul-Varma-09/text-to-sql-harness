import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { expectAccessible } from "../../test/axe";
import { testConfig } from "../../test/config";
import { finding } from "../../test/insightsBackend";
import { installAuthBackend, installInsightsBackend, renderApp } from "../../test/render";

const PASSWORD = "correct horse battery";

function signedIn(roles: string[], domains: string[] = []) {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("asha@example.in", PASSWORD, roles as never, { domains }));
  return installInsightsBackend(testConfig);
}

async function openFinding(title: RegExp) {
  const table = await screen.findByRole("table", { name: "Findings" });
  await userEvent.setup().click(await within(table).findByRole("button", { name: title }));
  return screen.findByRole("region", { name: "Finding" });
}

describe("insights inbox", () => {
  it("lists findings with impact, verdict and the evidence check", async () => {
    signedIn(["viewer"]);
    const { container } = renderApp(testConfig, "/insights");
    const table = await screen.findByRole("table", { name: "Findings" });
    await within(table).findByRole("button", { name: /Hyderabad lags/ });
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(2);
    const first = within(rows[0] as HTMLElement);
    expect(first.getByText("₹1,11,723")).toBeInTheDocument();
    expect(first.getByText("Laya: hold")).toBeInTheDocument();
    expect(first.getByText("Evidence verified")).toBeInTheDocument();
    expect(within(rows[1] as HTMLElement).getByText("Evidence mismatch")).toBeInTheDocument();
    await expectAccessible(container);
  });

  it("filters by type, verdict and status", async () => {
    const backend = signedIn(["viewer"]);
    renderApp(testConfig, "/insights");
    const table = await screen.findByRole("table", { name: "Findings" });
    await within(table).findByRole("button", { name: /Hyderabad lags/ });
    const user = userEvent.setup();
    await user.click(screen.getByRole("radio", { name: "Mistakes" }));
    expect(await within(table).findByRole("button", { name: /Billed value below/ })).toBeInTheDocument();
    expect(within(table).queryByRole("button", { name: /Hyderabad lags/ })).not.toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Verdict"), "reject");
    const last = backend.requests.at(-1);
    expect(last?.get("category")).toBe("mistake");
    expect(last?.get("verdict")).toBe("reject");
    expect(last?.getAll("status")).toEqual(["new", "accepted"]); // open by default
    await user.selectOptions(screen.getByLabelText("Status"), "dismissed");
    expect(await screen.findByText("No findings here")).toBeInTheDocument();
    expect(backend.requests.at(-1)?.getAll("status")).toEqual(["dismissed"]);
  });
});

describe("a finding in full", () => {
  it("shows the evidence, its re-check and Laya's reasons, and explains it in words", async () => {
    const backend = signedIn(["viewer"]);
    backend.findings = [finding("f-peer", { can_decide: false, can_send: false })];
    renderApp(testConfig, "/insights");
    const panel = await openFinding(/Hyderabad lags/);
    const evidence = within(panel).getByRole("region", { name: "Evidence" });
    expect(within(evidence).getByText("ratio of orders.revenue")).toBeInTheDocument();
    expect(within(evidence).getByText("2026-09-06 to 2026-12-04")).toBeInTheDocument();
    const verdict = within(panel).getByRole("region", { name: "Verdict" });
    expect(within(verdict).getByText(/Only 6 records behind it/)).toBeInTheDocument();
    expect(within(panel).queryByRole("form", { name: "Decision" })).not.toBeInTheDocument(); // a viewer reads
    expect(within(panel).queryByRole("form", { name: "Ticket" })).not.toBeInTheDocument();
    expect(backend.narrated).toBe(0); // only when asked
    await userEvent.setup().click(within(panel).getByRole("button", { name: "Explain in words" }));
    const words = await within(panel).findByRole("region", { name: "In words" });
    expect(await within(words).findByText(/far less per order/)).toBeInTheDocument();
  });

  it("accepts with a note", async () => {
    const backend = signedIn(["analyst"]);
    renderApp(testConfig, "/insights");
    const panel = await openFinding(/Hyderabad lags/);
    const user = userEvent.setup();
    await user.type(within(panel).getByLabelText(/^Note/), "pricing review");
    await user.click(within(panel).getByRole("button", { name: "Accept" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Accepted: Hyderabad lags its peers on revenue per order.");
    expect(backend.decisions).toEqual([{ id: "f-peer", verb: "accept", body: { note: "pricing review" } }]);
  });

  it("requests a ticket, which waits for an approver", async () => {
    const backend = signedIn(["analyst"]);
    renderApp(testConfig, "/insights");
    const panel = await openFinding(/Hyderabad lags/);
    const user = userEvent.setup();
    const ticket = within(panel).getByRole("form", { name: "Ticket" });
    await user.selectOptions(within(ticket).getByLabelText("Priority"), "high");
    await user.type(within(ticket).getByLabelText("Assignee"), "pricing-team");
    await user.click(within(ticket).getByRole("button", { name: "Request a ticket" }));
    expect(await screen.findByRole("status")).toHaveTextContent("waits in Approvals");
    expect(backend.tickets).toEqual([{ id: "f-peer", body: { priority: "high", assignee: "pricing-team" } }]);
  });
});

describe("digest", () => {
  it("is not offered to viewers", async () => {
    signedIn(["viewer"]);
    renderApp(testConfig, "/insights");
    await screen.findByRole("table", { name: "Findings" });
    expect(screen.queryByRole("tab", { name: "Digest" })).not.toBeInTheDocument();
  });

  it("previews the digest and sends the chosen findings for approval", async () => {
    const backend = signedIn(["analyst"]);
    backend.findings = [finding("f-peer"), finding("f-two", { title: "Pune lags its peers", impact: null })];
    renderApp(testConfig, "/insights");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("tab", { name: "Digest" }));
    const preview = await screen.findByRole("region", { name: "Digest preview" });
    expect(within(preview).getByText(/2 of 2 finding\(s\), ₹1,11,723 estimated at stake/)).toBeInTheDocument();
    await user.click(within(preview).getByRole("checkbox", { name: "About: Pune lags its peers" }));
    expect(within(preview).getByText(/1 of 2 finding\(s\)/)).toBeInTheDocument();
    const send = within(preview).getByRole("button", { name: "Send for approval" });
    expect(send).toBeDisabled(); // no recipients yet
    await user.type(within(preview).getByLabelText(/^Recipients/), "head@example.com, ops@example.com");
    await user.click(send);
    expect(await screen.findByRole("status")).toHaveTextContent("Digest of 1 finding(s) waits in Approvals");
    expect(backend.sent).toEqual([
      { finding_ids: ["f-peer"], recipients: ["head@example.com", "ops@example.com"], domain: null, note: "" },
    ]);
  });
});

describe("Laya's thresholds", () => {
  it("are read by everyone, with her rules", async () => {
    signedIn(["viewer"]);
    renderApp(testConfig, "/insights");
    await userEvent.setup().click(await screen.findByRole("tab", { name: "Laya's thresholds" }));
    const table = await screen.findByRole("table", { name: "Thresholds" });
    expect(within(table).getAllByRole("row")).toHaveLength(3);
    expect(screen.queryByRole("form", { name: /Thresholds for/ })).not.toBeInTheDocument();
    expect(screen.getByText("small-sample")).toBeInTheDocument();
  });

  it("are edited only by the domain's Domain Head, and can go back to the defaults", async () => {
    const backend = signedIn(["domain_head"], ["sales"]);
    backend.heads = ["sales"];
    renderApp(testConfig, "/insights");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("tab", { name: "Laya's thresholds" }));
    const form = await screen.findByRole("form", { name: "Thresholds for sales" });
    expect(screen.queryByRole("form", { name: "Thresholds for operations" })).not.toBeInTheDocument();
    const sample = within(form).getByLabelText(/^Minimum sample/);
    await user.clear(sample);
    await user.type(sample, "50");
    await user.type(within(form).getByLabelText(/^Why/), "thin pilot data");
    await user.click(within(form).getByRole("button", { name: "Save" }));
    expect(await within(form).findByRole("status")).toHaveTextContent("Saved Laya's thresholds for sales.");
    expect(backend.thresholdChanges).toEqual([{ domain: "sales", body: { min_sample: 50, note: "thin pilot data" } }]);
    const table = screen.getByRole("table", { name: "Thresholds" });
    expect(within(table).getByText("set by Domain Head")).toBeInTheDocument();
    await user.click(within(form).getByRole("button", { name: "Back to defaults" }));
    expect(await within(form).findByRole("status")).toHaveTextContent("sales is back on the defaults.");
    expect(backend.thresholdChanges.at(-1)).toEqual({ domain: "sales", body: null });
  });
});
