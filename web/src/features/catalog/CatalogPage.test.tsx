import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { testConfig } from "../../test/config";
import { installAuthBackend, installSourcesBackend, renderApp } from "../../test/render";
import { sourceView } from "../../test/sourcesBackend";

const PASSWORD = "correct horse battery";
const CATALOG = testConfig.uiRoutes.catalog;

function asAnalyst(registered = true) {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("analyst@example.in", PASSWORD, ["analyst"]));
  const backend = installSourcesBackend(testConfig);
  backend.add(sourceView("dw_ch", { registered, display_name: "Warehouse" }));
  return backend;
}

describe("catalog browser", () => {
  it("lists objects by database and filters them", async () => {
    asAnalyst();
    renderApp(testConfig, CATALOG);
    const list = await screen.findByRole("navigation", { name: "Objects" });
    expect(await within(list).findByText("sz_trip")).toBeInTheDocument();
    expect(within(list).getByRole("heading", { name: "bronze" })).toBeInTheDocument();
    expect(within(list).getByRole("heading", { name: "silver" })).toBeInTheDocument();
    expect(within(list).getByText("3 of 3 objects")).toBeInTheDocument();

    const user = userEvent.setup();
    await user.type(within(list).getByLabelText("Find an object"), "delivery trip");
    expect(within(list).getByText("1 of 3 objects")).toBeInTheDocument(); // matched by description
    expect(within(list).queryByText("sz_fc_master")).not.toBeInTheDocument();
  });

  it("shows an object's columns with profiles, groups, descriptions and joins", async () => {
    asAnalyst();
    renderApp(testConfig, `${CATALOG}?source=dw_ch&object=silver.sz_trip`);
    const panel = await screen.findByRole("article", { name: "silver.sz_trip" });
    expect(await within(panel).findByText("One row per delivery trip.")).toBeInTheDocument();
    const columns = within(panel).getByRole("table", { name: "Columns" });
    const fc = within(columns).getByRole("rowheader", { name: "fc_code" }).closest("tr");
    expect(fc).not.toBeNull();
    const row = within(fc as HTMLElement);
    expect(row.getByText("Nullable(String)")).toBeInTheDocument();
    expect(row.getByText("approved")).toBeInTheDocument(); // a reviewed group is marked
    expect(row.getByText("Fulfilment centre the trip left from.")).toBeInTheDocument();
    expect(row.getByText("8%")).toBeInTheDocument();
    expect(row.getByText("FC00003 (7), FC00011 (6)")).toBeInTheDocument();
    const closeKm = within(columns).getByRole("rowheader", { name: "close_km" }).closest("tr");
    expect(within(closeKm as HTMLElement).getByText("odometer at close")).toBeInTheDocument(); // the source's comment
    const keys = within(columns).getByRole("rowheader", { name: /trip_id/ });
    expect(keys).toHaveTextContent("primary key, sort key");

    await userEvent.setup().click(within(panel).getByRole("tab", { name: /Joins/ }));
    const joins = within(panel).getByRole("region", { name: "Joins to other objects" });
    expect(within(joins).getByText("silver.sz_trip.fc_code = silver.sz_fc_master.fc_code")).toBeInTheDocument();
    expect(within(joins).getByText("many to one")).toBeInTheDocument();
    expect(within(joins).getByText(/evidence: name match, value overlap/)).toBeInTheDocument();
  });

  it("follows a join to the other object", async () => {
    asAnalyst();
    const { router } = renderApp(testConfig, `${CATALOG}?source=dw_ch&object=silver.sz_trip`);
    const panel = await screen.findByRole("article", { name: "silver.sz_trip" });
    const user = userEvent.setup();
    await user.click(await within(panel).findByRole("tab", { name: /Joins/ }));
    const joins = within(panel).getByRole("region", { name: "Joins to other objects" });
    await user.click(within(joins).getByRole("button", { name: "silver.sz_fc_master" }));
    const master = await screen.findByRole("article", { name: "silver.sz_fc_master" });
    await user.click(await within(master).findByRole("tab", { name: /Joins/ }));
    const incoming = within(master).getByRole("region", { name: "Joins from other objects" });
    expect(within(incoming).getByRole("button", { name: "silver.sz_trip" })).toBeInTheDocument();
    expect(router.state.location.search).toBe("?source=dw_ch&object=silver.sz_fc_master");
  });

  it("points to the Sources page when nothing is registered", async () => {
    asAnalyst(false);
    renderApp(testConfig, CATALOG);
    expect(await screen.findByText(/No source is registered yet/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Sources" })).toHaveAttribute("href", testConfig.uiRoutes.sources);
  });

  it("filters objects by database and columns by name and group", async () => {
    asAnalyst();
    renderApp(testConfig, `${CATALOG}?source=dw_ch&object=silver.sz_trip`);
    const list = await screen.findByRole("navigation", { name: "Objects" });
    await within(list).findByText("sz_trip");
    const user = userEvent.setup();
    await user.selectOptions(within(list).getByLabelText("Database"), "bronze");
    expect(within(list).getByText("1 of 3 objects")).toBeInTheDocument();
    expect(within(list).queryByText("sz_trip")).not.toBeInTheDocument();

    const panel = await screen.findByRole("article", { name: "silver.sz_trip" });
    const columns = within(panel).getByRole("table", { name: "Columns" });
    await user.type(within(panel).getByLabelText("Find a column"), "fc");
    expect(within(columns).getAllByRole("rowheader").map((h) => h.textContent)).toEqual(["fc_code"]);
    await user.clear(within(panel).getByLabelText("Find a column"));
    await user.selectOptions(within(panel).getByLabelText("Group"), "__none");
    expect(within(columns).getAllByRole("rowheader").map((h) => h.textContent)).toEqual(["close_km"]);
  });

  it("marks a column whose numbers are stored as text", async () => {
    const backend = asAnalyst();
    const trip = backend.catalog.details["silver.sz_trip"];
    const closeKm = trip?.column_views.find((c) => c.name === "close_km");
    if (!closeKm) throw new Error("fixture changed");
    closeKm.numbers_as_text = true;
    renderApp(testConfig, `${CATALOG}?source=dw_ch&object=silver.sz_trip`);
    const panel = await screen.findByRole("article", { name: "silver.sz_trip" });
    const row = within(panel).getByRole("rowheader", { name: "close_km" }).closest("tr") as HTMLElement;
    expect(within(row).getByText("number stored as text")).toBeInTheDocument();
    const fc = within(panel).getByRole("rowheader", { name: "fc_code" }).closest("tr") as HTMLElement;
    expect(within(fc).queryByText("number stored as text")).not.toBeInTheDocument();
  });

});
