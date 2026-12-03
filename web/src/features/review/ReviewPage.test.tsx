import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { Role } from "../../auth";
import type { RuntimeConfig } from "../../config";
import { testConfig } from "../../test/config";
import { installAuthBackend, installReviewBackend, installSourcesBackend, renderApp } from "../../test/render";
import { reviewItem } from "../../test/reviewBackend";
import { sourceView } from "../../test/sourcesBackend";

const PASSWORD = "correct horse battery";
const REVIEW = testConfig.uiRoutes.review;
const JOIN = "silver.sz_employee.enterprise_fc_code = silver.sz_fc_master.fc_code";

function signedIn(role: Role = "data_steward", config: RuntimeConfig = testConfig) {
  const auth = installAuthBackend(config);
  auth.signIn(auth.addUser(`${role}@example.in`, PASSWORD, [role]));
  installSourcesBackend(config).add(sourceView("dw_ch", { registered: true, display_name: "Warehouse" }));
  return installReviewBackend(config);
}

const queue = () => screen.findByRole("table", { name: "Review queue" });

describe("review queue", () => {
  it("ranks items by priority with what each proposes", async () => {
    signedIn();
    renderApp(testConfig, REVIEW);
    const table = await queue();
    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows.map((r) => within(r).getByRole("rowheader").querySelector("button")?.textContent)).toEqual([
      JOIN,
      "silver.sz_trip.trip_status is status",
      "Odometer reading when the trip closed.",
    ]);
    const join = within(rows[0] as HTMLElement);
    expect(join.getByText("Join")).toBeInTheDocument();
    expect(join.getByText("80%")).toBeInTheDocument();
    expect(join.getByText("115")).toBeInTheDocument();
    expect(within(rows[1] as HTMLElement).getByText("changed since approved")).toBeInTheDocument();
    expect(screen.getByText(/3 items need a decision/)).toBeInTheDocument();
  });

  it("approves a selection in bulk at the versions seen, with a note", async () => {
    const backend = signedIn();
    renderApp(testConfig, REVIEW);
    const table = await queue();
    const user = userEvent.setup();
    const bar = screen.getByRole("toolbar", { name: "Decide selected" });
    expect(within(bar).getByRole("button", { name: "Approve" })).toBeDisabled();

    await user.click(within(table).getByLabelText("Select all on this page"));
    await user.click(within(table).getByLabelText("Select silver.sz_trip.close_km"));
    expect(within(bar).getByText("2 selected")).toBeInTheDocument();
    await user.type(within(bar).getByLabelText(/Note/), "checked against the HR system");
    await user.click(within(bar).getByRole("button", { name: "Approve" }));

    expect(await screen.findByRole("status")).toHaveTextContent("2 approved.");
    expect(backend.decisions).toEqual([
      {
        decision: "approve",
        note: "checked against the HR system",
        items: [
          { artifact_id: "a-join", version: 3 },
          { artifact_id: "b-group", version: 4 },
        ],
      },
    ]);
    await waitFor(() => expect(within(table).getAllByRole("row")).toHaveLength(2)); // header + 1 left
    expect(screen.getByText(/1 item needs a decision/)).toBeInTheDocument();
    expect(within(bar).getByText("0 selected")).toBeInTheDocument();
  });

  it("leaves items that changed since they were seen", async () => {
    const backend = signedIn();
    renderApp(testConfig, REVIEW);
    const table = await queue();
    const user = userEvent.setup();
    await user.click(within(table).getByLabelText("Select silver.sz_trip.trip_status"));
    await user.click(within(table).getByLabelText("Select silver.sz_trip.close_km"));
    backend.bump("b-group"); // a new ingestion run changed it meanwhile
    await user.click(screen.getByRole("button", { name: "Reject" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "1 rejected, 1 changed since you saw them (left for another look).",
    );
    expect(backend.items.find((i) => i.artifact_id === "b-group")?.status).toBe("review");
  });

  it("shows an item's evidence and proposed values, and decides it", async () => {
    const backend = signedIn();
    renderApp(testConfig, `${REVIEW}?item=a-join`);
    const panel = await screen.findByRole("article", {
      name: "silver.sz_employee.enterprise_fc_code->silver.sz_fc_master.fc_code",
    });
    expect(within(panel).getByText("Why it is here: tier: impact 115 >= 50")).toBeInTheDocument();
    const evidence = within(panel).getByRole("region", { name: "Evidence" });
    expect(within(evidence).getByText("value overlap")).toBeInTheDocument();
    expect(within(evidence).getByText("24 of 24 sampled distinct values are in the parent")).toBeInTheDocument();
    expect(within(evidence).getByRole("meter", { name: "name match score" })).toHaveAttribute("aria-valuenow", "0.6");
    const values = within(panel).getByRole("region", { name: "Proposed values" });
    expect(within(values).getByText("many_to_one")).toBeInTheDocument();
    expect(within(values).getByText('{"object":"silver.sz_fc_master","column":"fc_code"}')).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(within(panel).getByRole("button", { name: "Approve" }));
    expect(await screen.findByRole("status")).toHaveTextContent("1 approved.");
    expect(backend.decisions[0]?.items).toEqual([{ artifact_id: "a-join", version: 3 }]);
    await waitFor(() => expect(within(panel).getByRole("button", { name: "Approve" })).toBeDisabled());
  });

  it("shows what changed since the last decision on a re-review", async () => {
    signedIn();
    const { router } = renderApp(testConfig, REVIEW);
    const table = await queue();
    const user = userEvent.setup();
    await user.click(within(table).getByRole("button", { name: "silver.sz_trip.trip_status is status" }));
    const diff = await screen.findByRole("region", { name: "Changes since the last decision" });
    expect(within(diff).getByText(/Version 2 was approved by user:u-9/)).toBeInTheDocument();
    const changes = within(diff).getByRole("table", { name: "Field changes" });
    const group = within(within(changes).getByRole("rowheader", { name: "group" }).closest("tr") as HTMLElement);
    expect(group.getByText("id")).toBeInTheDocument();
    expect(group.getByText("status")).toBeInTheDocument();
    expect(within(diff).getByText("New evidence: status type")).toBeInTheDocument();
    expect(within(diff).getByText("Evidence lost: id name")).toBeInTheDocument();
    expect(router.state.location.search).toBe("?item=b-group");
  });

  it("hides bookkeeping fields from the proposed values", async () => {
    signedIn();
    renderApp(testConfig, `${REVIEW}?item=c-desc`);
    const panel = await screen.findByRole("article", { name: "silver.sz_trip.close_km" });
    const values = within(panel).getByRole("region", { name: "Proposed values" });
    expect(within(values).getByText("Odometer reading when the trip closed.")).toBeInTheDocument();
    expect(within(values).queryByText("input_hash")).not.toBeInTheDocument();
  });

  it("pages through the queue", async () => {
    const config: RuntimeConfig = { ...testConfig, ui: { ...testConfig.ui, pageSize: 2 } };
    const backend = signedIn("data_steward", config);
    renderApp(config, REVIEW);
    const table = await queue();
    expect(screen.getByText("Page 1 of 2")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => expect(within(table).getAllByRole("row")).toHaveLength(2));
    expect(screen.getByText("Page 2 of 2")).toBeInTheDocument();
    expect(backend.pageRequests.at(-1)?.get("offset")).toBe("2");
    expect(backend.pageRequests.at(-1)?.get("limit")).toBe("2");
  });

  it("filters by source and kind", async () => {
    const backend = signedIn();
    const { router } = renderApp(testConfig, REVIEW);
    await queue();
    const user = userEvent.setup();
    await user.selectOptions(screen.getByLabelText("Kind"), "relationship");
    await waitFor(() => expect(backend.pageRequests.at(-1)?.get("kind")).toBe("relationship"));
    expect(await screen.findByText(/1 item needs a decision/)).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText("Source"), "dw_ch");
    await waitFor(() => expect(backend.pageRequests.at(-1)?.get("source_id")).toBe("dw_ch"));
    expect(router.state.location.search).toBe("?kind=relationship&source=dw_ch");
  });

  it("says so when nothing needs a decision", async () => {
    const backend = signedIn();
    backend.items = [reviewItem("x", { status: "approved" })];
    renderApp(testConfig, REVIEW);
    expect(await screen.findByText(/Nothing needs a decision/)).toBeInTheDocument();
  });

  it("is only for stewards, domain heads and admins", async () => {
    signedIn("analyst");
    renderApp(testConfig, REVIEW);
    expect(await screen.findByRole("heading", { name: /not allowed|Page not found|access/i })).toBeInTheDocument();
    expect(screen.queryByRole("table", { name: "Review queue" })).not.toBeInTheDocument();
  });

  it("counts each kind in the summary tiles, which filter the queue", async () => {
    const backend = signedIn();
    const { router } = renderApp(testConfig, REVIEW);
    await queue();
    const tile = (name: RegExp) => screen.getByRole("button", { name });
    await waitFor(() => expect(tile(/^Joins/)).toHaveTextContent("1"));
    expect(tile(/^All waiting/)).toHaveTextContent("3");
    expect(tile(/^Column groups/)).toHaveTextContent("1");
    await userEvent.setup().click(tile(/^Descriptions/));
    await waitFor(() => expect(router.state.location.search).toBe("?kind=description"));
    expect(tile(/^Descriptions/)).toHaveAttribute("aria-pressed", "true");
    await waitFor(() => expect(backend.pageRequests.at(-1)?.get("kind")).toBe("description"));
  });

  it("lists numbers stored as text with their own tile", async () => {
    const backend = signedIn();
    backend.items.push(
      reviewItem("d-numtext", {
        kind: "numeric_text",
        subject: "silver.sz_returns.percent_delivered",
        payload: {
          object: "silver.sz_returns",
          column: "percent_delivered",
          native_type: "String",
          suggested_type: "decimal",
          examples: ["92.5", "88"],
        },
        confidence: 0.9,
        impact: null,
        priority: 0.1,
        updated_by: "rules:column_types",
      }),
    );
    renderApp(testConfig, REVIEW);
    const table = await queue();
    expect(
      within(table).getByRole("button", { name: "silver.sz_returns.percent_delivered holds numbers as String" }),
    ).toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole("button", { name: /^Numbers as text/ })).toHaveTextContent("1"));
  });

});
