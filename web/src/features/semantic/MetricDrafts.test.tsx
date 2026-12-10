import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { Role } from "../../auth";
import { expectAccessible } from "../../test/axe";
import { testConfig } from "../../test/config";
import { installAuthBackend, installSemanticBackend, installSourcesBackend, renderApp } from "../../test/render";
import { sourceView } from "../../test/sourcesBackend";

const PASSWORD = "correct horse battery";
const DRAFTS = `${testConfig.uiRoutes.semantic}?view=drafts`;

function signedIn(role: Role) {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser(`${role}@example.in`, PASSWORD, [role]));
  installSourcesBackend(testConfig).add(sourceView("dw_ch", { registered: true }));
  return installSemanticBackend(testConfig);
}

describe("metric drafts", () => {
  it("drafts from a source's query log, then accepts a draft under a new name, uncertified", async () => {
    const backend = signedIn("data_steward");
    renderApp(testConfig, DRAFTS);
    const user = userEvent.setup();
    expect(await screen.findByText("No open drafts")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Draft from logs" }));
    expect(await screen.findByText(/Read 120 logged statements from dw_ch, 1 new draft/)).toBeInTheDocument();
    expect(backend.draftRuns).toEqual(["dw_ch"]);
    const drafts = await screen.findByRole("list", { name: "Drafts" });
    const item = await within(drafts).findByRole("listitem");
    expect(item).toHaveTextContent("orders.delivered_revenue");
    expect(item).toHaveTextContent("sum(total_amount) where order_status = delivered");
    expect(item).toHaveTextContent("Revenue from delivered orders only.");
    expect(item).toHaveTextContent("delivered GMV");
    await expectAccessible();

    const name = within(item).getByLabelText("Name for orders.delivered_revenue");
    fireEvent.change(name, { target: { value: "revenue_delivered" } });
    fireEvent.change(within(item).getByLabelText("Note for orders.delivered_revenue"), { target: { value: "finance uses it" } });
    await user.click(within(item).getByRole("button", { name: "Accept" }));
    expect(await screen.findByText("orders.revenue_delivered added, uncertified: its Domain Head certifies it.")).toBeInTheDocument();
    expect(backend.accepted).toEqual([{ id: "d1", name: "revenue_delivered", note: "finance uses it" }]);
    const saved = backend.model.entities.find((e) => e.name === "orders")?.metrics.find((m) => m.name === "revenue_delivered");
    expect(saved?.certified).toBe(false);
    await waitFor(() => expect(screen.getByText("No open drafts")).toBeInTheDocument());

    await user.click(screen.getByRole("radio", { name: "Accepted" }));
    const accepted = await within(await screen.findByRole("list", { name: "Drafts" })).findByRole("listitem");
    expect(accepted).toHaveTextContent("orders.revenue_delivered");
    expect(accepted).toHaveTextContent("Accepted by user:steward");
  });

  it("dismisses a draft for good", async () => {
    const backend = signedIn("data_steward");
    backend.drafts = [backend.draftOnRun];
    renderApp(testConfig, DRAFTS);
    const user = userEvent.setup();
    const item = await within(await screen.findByRole("list", { name: "Drafts" })).findByRole("listitem");
    await user.click(within(item).getByRole("button", { name: "Dismiss" }));
    expect(await screen.findByText("Dismissed orders.delivered_revenue: it won't be drafted again.")).toBeInTheDocument();
    expect(backend.dismissed).toEqual([{ id: "d1", note: "" }]);
  });

  it("shows analysts the drafts without letting them act", async () => {
    const backend = signedIn("analyst");
    backend.drafts = [backend.draftOnRun];
    renderApp(testConfig, DRAFTS);
    const item = await within(await screen.findByRole("list", { name: "Drafts" })).findByRole("listitem");
    expect(item).toHaveTextContent("orders.delivered_revenue");
    expect(screen.queryByRole("button", { name: "Draft from logs" })).not.toBeInTheDocument();
    expect(within(item).queryByRole("button", { name: "Accept" })).not.toBeInTheDocument();
  });
});
