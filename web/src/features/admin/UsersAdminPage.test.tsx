import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { testConfig } from "../../test/config";
import { renderApp, installAuthBackend } from "../../test/render";

const PASSWORD = "correct horse battery";

function asAdmin() {
  const backend = installAuthBackend(testConfig);
  backend.signIn(backend.addUser("emp1", PASSWORD, ["admin"], { display_name: "Root Admin" }));
  return backend;
}

async function peopleTable() {
  return screen.findByRole("region", { name: "People" });
}

describe("people and database roles admin", () => {
  it("lists who has signed in, with their roles", async () => {
    const backend = asAdmin();
    backend.addUser("emp2", PASSWORD, ["viewer"], { display_name: "Asha Patil" });
    renderApp(testConfig, "/admin");
    const table = await peopleTable();
    const asha = (await within(table).findByText("Asha Patil")).closest("tr");
    if (!asha) throw new Error("row missing");
    expect(within(asha).getByText("viewer")).toBeInTheDocument();
    expect(within(table).getByText("Root Admin")).toBeInTheDocument();
    expect(within(table).getByText("you")).toBeInTheDocument();
  });

  it("offers no way to create, edit or reset anyone", async () => {
    const backend = asAdmin();
    backend.addUser("emp2", PASSWORD, ["viewer"], { display_name: "Asha Patil" });
    renderApp(testConfig, "/admin");
    const table = await peopleTable();
    await within(table).findByText("Asha Patil");
    expect(screen.queryByRole("button", { name: /new user/i })).not.toBeInTheDocument();
    expect(within(table).queryAllByRole("button")).toEqual([]);
  });

  it("maps an app role to a database role", async () => {
    const backend = asAdmin();
    renderApp(testConfig, "/admin");
    await userEvent.setup().click(await screen.findByRole("tab", { name: "Database roles" }));
    const panel = await screen.findByRole("region", { name: "Database roles" });
    const field = await within(panel).findByLabelText("Database role for viewer");
    expect(field).toHaveAttribute("placeholder", "harness_ro");
    const user = userEvent.setup();
    await user.type(field, "sales_reader");
    const row = field.closest("tr");
    if (!row) throw new Error("row missing");
    await user.click(within(row).getByRole("button", { name: "Save" }));
    await within(row).findByDisplayValue("sales_reader");
    expect(backend.mappings).toEqual({ viewer: "sales_reader" });
  });

  it("filters people by name and role", async () => {
    const backend = asAdmin();
    backend.addUser("emp2", PASSWORD, ["viewer"], { display_name: "Asha Patil" });
    backend.addUser("emp3", PASSWORD, ["analyst"], { display_name: "Kabir Shah" });
    renderApp(testConfig, "/admin");
    const table = await peopleTable();
    await within(table).findByText("Asha Patil");
    const user = userEvent.setup();
    const names = () => within(table).queryAllByRole("rowheader").map((e) => e.firstChild?.textContent);

    await user.selectOptions(screen.getByLabelText("Role"), "analyst");
    expect(names()).toEqual(["Kabir Shah"]);
    await user.selectOptions(screen.getByLabelText("Role"), "");
    await user.type(screen.getByLabelText("Search people"), "root");
    expect(names()).toEqual(["Root Admin"]);
  });
});
