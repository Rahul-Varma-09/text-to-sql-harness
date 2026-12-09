import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { Role } from "../../auth";
import { expectAccessible } from "../../test/axe";
import { testConfig } from "../../test/config";
import { installAuthBackend, installSemanticBackend, renderApp } from "../../test/render";

const PASSWORD = "correct horse battery";
const SEMANTIC = testConfig.uiRoutes.semantic;

function signedIn(role: Role = "data_steward") {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser(`${role}@example.in`, PASSWORD, [role])); // a domain head heads "sales"
  return installSemanticBackend(testConfig);
}

const panel = (name: string) => screen.findByRole("article", { name });

describe("semantic catalog", () => {
  it("lists entities by domain with their metrics, certification and the model's totals", async () => {
    signedIn("analyst");
    renderApp(testConfig, SEMANTIC);
    const orders = await panel("orders");
    const nav = screen.getByRole("navigation", { name: "Entities" });
    expect(within(nav).getByText("sales")).toBeInTheDocument();
    expect(within(nav).getByText("operations")).toBeInTheDocument();
    expect(screen.getByText("1 of 3")).toBeInTheDocument(); // certified metrics tile

    const metrics = within(orders).getByRole("table", { name: "Metrics" });
    const revenue = within(metrics).getByRole("row", { name: /revenue/ });
    expect(within(revenue).getByText("sum(total_amount)")).toBeInTheDocument();
    expect(within(revenue).getByText("where order_status ≠ Cancelled")).toBeInTheDocument();
    expect(within(revenue).getByText("certified")).toBeInTheDocument();
    expect(within(metrics).getByRole("row", { name: /order_count/ })).toHaveTextContent("not yet");
    expect(within(orders).getByText("order_date has no description")).toBeInTheDocument();
    await expectAccessible();
  });

  it("lets an analyst read but not change anything", async () => {
    signedIn("analyst");
    renderApp(testConfig, SEMANTIC);
    const orders = await panel("orders");
    expect(screen.queryByRole("button", { name: "New entity" })).not.toBeInTheDocument();
    expect(within(orders).queryByRole("tab", { name: "Edit definition" })).not.toBeInTheDocument();
    expect(within(orders).queryByRole("button", { name: /Certify/ })).not.toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("tab", { name: /Vocabulary/ }));
    expect(await screen.findByRole("table", { name: "Vocabulary" })).toHaveTextContent("gross sales");
    expect(screen.queryByRole("button", { name: "Save vocabulary" })).not.toBeInTheDocument();
  });

  it("follows joins to the other entity", async () => {
    signedIn("analyst");
    renderApp(testConfig, SEMANTIC);
    const user = userEvent.setup();
    await user.click(within(await panel("orders")).getByRole("tab", { name: /Joins/ }));
    const joins = screen.getByRole("table", { name: "Joins" });
    expect(joins).toHaveTextContent("orders.vehicle_id = vehicles.vehicle_id");
    await user.click(within(joins).getByRole("button", { name: "vehicles" }));
    const vehicles = await panel("vehicles");
    await user.click(within(vehicles).getByRole("tab", { name: /Joins/ }));
    expect(screen.getByRole("table", { name: "Joins" })).toHaveTextContent("declared on orders");
  });

  it("lets a Domain Head certify only its own domain's metrics, with a note", async () => {
    const backend = signedIn("domain_head");
    renderApp(testConfig, SEMANTIC);
    const orders = await panel("orders");
    const user = userEvent.setup();
    await user.click(within(orders).getByRole("button", { name: "Certify order_count" }));
    const form = within(orders).getByRole("group", { name: "Certify order_count" });
    fireEvent.change(within(form).getByLabelText(/Note/), { target: { value: "checked against finance" } });
    await user.click(within(form).getByRole("button", { name: "Certify" }));
    await waitFor(() => expect(within(orders).getByRole("row", { name: /order_count/ })).toHaveTextContent("certified"));
    expect(backend.certifications).toEqual([
      { entity: "orders", metric: "order_count", certified: true, note: "checked against finance" },
    ]);
    expect(within(orders).getByRole("button", { name: "Withdraw revenue" })).toBeInTheDocument();

    await user.click(within(screen.getByRole("navigation", { name: "Entities" })).getByRole("button", { name: /vehicles/ }));
    const vehicles = await panel("vehicles");
    expect(within(vehicles).queryByRole("button", { name: /Certify/ })).not.toBeInTheDocument(); // operations
  });

  it("saves an edited definition with a note, and shows why a save is refused", async () => {
    const backend = signedIn();
    renderApp(testConfig, SEMANTIC);
    const user = userEvent.setup();
    const vehicles = await (async () => {
      await panel("orders");
      await user.click(within(screen.getByRole("navigation", { name: "Entities" })).getByRole("button", { name: /vehicles/ }));
      return panel("vehicles");
    })();
    await user.click(within(vehicles).getByRole("tab", { name: "Edit definition" }));
    const editor = within(vehicles).getByLabelText("Definition (JSON)");
    const edited = { ...backend.model.entities[1], description: "Delivery vehicles, one row each." };
    fireEvent.change(editor, { target: { value: JSON.stringify(edited) } });

    backend.refuseWith = [
      { severity: "error", code: "unknown_column", entity: "vehicles", member: "city", message: "column city is not in silver.sz_vehicle" },
    ];
    await user.click(within(vehicles).getByRole("button", { name: "Save changes" }));
    expect(await within(vehicles).findByRole("alert")).toHaveTextContent("column city is not in silver.sz_vehicle");
    expect(backend.puts).toEqual([]);

    backend.refuseWith = [];
    fireEvent.change(within(vehicles).getByLabelText(/Note/), { target: { value: "clearer wording" } });
    await user.click(within(vehicles).getByRole("button", { name: "Save changes" }));
    await waitFor(() => expect(backend.puts).toHaveLength(1));
    expect(backend.puts[0]).toMatchObject({ name: "vehicles", note: "clearer wording", body: { description: "Delivery vehicles, one row each." } });
    expect(await screen.findByText("Delivery vehicles, one row each.")).toBeInTheDocument();
  });

  it("refuses JSON that doesn't parse or renames the entity before sending it", async () => {
    const backend = signedIn();
    renderApp(testConfig, SEMANTIC);
    const user = userEvent.setup();
    const orders = await panel("orders");
    await user.click(within(orders).getByRole("tab", { name: "Edit definition" }));
    const editor = within(orders).getByLabelText("Definition (JSON)");
    fireEvent.change(editor, { target: { value: "{ not json" } });
    expect(within(orders).getByText(/Not valid JSON/)).toBeInTheDocument();
    expect(within(orders).getByRole("button", { name: "Save changes" })).toBeDisabled();
    fireEvent.change(editor, { target: { value: JSON.stringify({ ...backend.model.entities[0], name: "sales_orders" }) } });
    expect(within(orders).getByText(/Renaming isn't a save/)).toBeInTheDocument();
    expect(within(orders).getByRole("button", { name: "Save changes" })).toBeDisabled();
  });

  it("creates a new entity and deletes one after confirming", async () => {
    const backend = signedIn();
    renderApp(testConfig, SEMANTIC);
    const user = userEvent.setup();
    await panel("orders");
    await user.click(screen.getByRole("button", { name: "New entity" }));
    const card = screen.getByRole("region", { name: "New entity" });
    const template = JSON.parse((within(card).getByLabelText("Definition (JSON)") as HTMLTextAreaElement).value) as { name: string };
    fireEvent.change(within(card).getByLabelText("Definition (JSON)"), {
      target: { value: JSON.stringify({ ...template, name: "trips", table: "silver.sz_trip", primary_key: "trip_id" }) },
    });
    await user.click(within(card).getByRole("button", { name: "Create entity" }));
    const trips = await panel("trips");
    expect(backend.puts.map((p) => p.name)).toEqual(["trips"]);

    await user.click(within(trips).getByRole("tab", { name: "Edit definition" }));
    await user.click(within(trips).getByRole("button", { name: "Delete entity" }));
    await user.click(within(within(trips).getByRole("group", { name: "Confirm delete" })).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(backend.deletes).toEqual([{ name: "trips", note: "" }]));
    expect(await panel("orders")).toBeInTheDocument();
  });

  it("shows an entity's history to editors", async () => {
    signedIn();
    renderApp(testConfig, SEMANTIC);
    const orders = await panel("orders");
    await userEvent.setup().click(within(orders).getByRole("tab", { name: "History" }));
    const history = await within(orders).findByRole("list", { name: "History" });
    expect(history).toHaveTextContent("metric certify");
    expect(history).toHaveTextContent("matches finance");
  });

  it("edits the vocabulary and flags terms pointing nowhere", async () => {
    const backend = signedIn();
    renderApp(testConfig, SEMANTIC + "?view=vocabulary");
    const user = userEvent.setup();
    await screen.findByRole("table", { name: "Vocabulary" });
    await user.click(screen.getByRole("button", { name: "Remove fleet" }));
    await user.click(screen.getByRole("button", { name: "Add term" }));
    fireEvent.change(screen.getByLabelText("Term 2"), { target: { value: "trucks" } });
    fireEvent.change(screen.getByLabelText("Meaning of trucks"), { target: { value: "vehicle" } });
    expect(screen.getByText("Not an entity or member in the model.")).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Meaning of trucks"), { target: { value: "vehicles" } });
    expect(screen.queryByText("Not an entity or member in the model.")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Save vocabulary" }));
    await waitFor(() => expect(backend.vocabularies).toHaveLength(1));
    expect(backend.vocabularies[0]?.body).toEqual({ terms: { "gross sales": "orders.revenue", trucks: "vehicles" } });
    expect(await screen.findByText("Vocabulary saved.")).toBeInTheDocument();
  });

  it("lists the model's issues and rebuilds the indexes on request", async () => {
    const backend = signedIn();
    renderApp(testConfig, SEMANTIC + "?view=issues");
    expect(await screen.findByRole("list", { name: "Issues" })).toHaveTextContent("order_date has no description");
    await userEvent.setup().click(screen.getByRole("button", { name: "Rebuild indexes" }));
    const bar = await screen.findByRole("progressbar", { name: "Index rebuild progress" });
    await waitFor(() => expect(bar).toHaveAttribute("aria-valuenow", "38"));
    expect(screen.getByText("38%")).toBeInTheDocument();
    expect(screen.getByText(/Embedding 40 cards · 20 of 53/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Rebuilding…" })).toBeDisabled();
    expect(await screen.findByText(/4 of 40 cards embedded \(the rest were unchanged\); 12 new of 30 values embedded/, {}, { timeout: 3000 })).toBeInTheDocument();
    expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
    expect(backend.rebuilds).toBe(1);
  });

  it("lets a Domain Head pick metrics across entities and certify them in one go", async () => {
    const backend = signedIn("domain_head");
    renderApp(testConfig, SEMANTIC);
    const user = userEvent.setup();
    const orders = await panel("orders");
    await user.click(within(orders).getByRole("button", { name: "select the 1 not yet certified" }));
    await user.click(within(orders).getByRole("checkbox", { name: "Select revenue" }));
    const bar = screen.getByRole("region", { name: "Bulk certification" });
    expect(bar).toHaveTextContent("2 metrics selected · 1 already certified");
    expect(within(orders).getByRole("checkbox", { name: "Select every metric of orders" })).toBeChecked();
    fireEvent.change(within(bar).getByLabelText(/Note for all/), { target: { value: "quarterly review" } });
    await user.click(within(bar).getByRole("button", { name: "Certify 1" }));
    await waitFor(() => expect(within(orders).getByRole("row", { name: /order_count/ })).toHaveTextContent("certified"));
    expect(backend.bulk).toEqual([{ refs: ["orders.order_count", "orders.revenue"], certified: true, note: "quarterly review" }]);
    expect(screen.queryByRole("region", { name: "Bulk certification" })).not.toBeInTheDocument();
    expect(backend.certifications).toEqual([]); // one bulk request, not one per metric
    await expectAccessible(document.body);
  });
});
