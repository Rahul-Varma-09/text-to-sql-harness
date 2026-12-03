import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { testConfig } from "../../test/config";
import { renderApp, installAuthBackend } from "../../test/render";

const PASSWORD = "correct horse battery";

function asAdmin() {
  const backend = installAuthBackend(testConfig);
  backend.signIn(backend.addUser("root@example.in", PASSWORD, ["admin"]));
  return backend;
}

async function usersTable() {
  return screen.findByRole("region", { name: "Users" });
}

/** The create form opens from the page header's "New user" button. */
async function newUserForm() {
  await userEvent.setup().click(await screen.findByRole("button", { name: "New user" }));
  return screen.findByRole("form", { name: "New user" });
}

describe("users and roles admin", () => {
  it("lists users", async () => {
    const backend = asAdmin();
    backend.addUser("asha@example.in", PASSWORD, ["viewer"]);
    renderApp(testConfig, "/admin");
    const table = await usersTable();
    expect(await within(table).findByText("asha@example.in")).toBeInTheDocument();
    expect(within(table).getByText("root@example.in")).toBeInTheDocument();
  });

  it("creates a user who must change the temporary password", async () => {
    const backend = asAdmin();
    renderApp(testConfig, "/admin");
    const form = await newUserForm();
    const user = userEvent.setup();
    await user.type(within(form).getByLabelText("Email"), "kabir@example.in");
    await user.type(within(form).getByLabelText("Name"), "Kabir");
    await user.type(within(form).getByLabelText("Temporary password"), "temporary password");
    await user.click(within(form).getByLabelText("domain_head"));
    await user.type(within(form).getByLabelText(/Domains headed/), "sales, finance");
    await user.click(within(form).getByRole("button", { name: "Create user" }));

    expect(await within(await usersTable()).findByText("kabir@example.in")).toBeInTheDocument();
    const created = [...backend.users.values()].find((u) => u.view.email === "kabir@example.in");
    expect(created?.view).toMatchObject({
      roles: ["viewer", "domain_head"],
      domains: ["sales", "finance"],
      must_change_password: true,
    });
  });

  it("shows the server's reason when creation fails", async () => {
    const backend = asAdmin();
    backend.addUser("asha@example.in", PASSWORD, ["viewer"]);
    renderApp(testConfig, "/admin");
    const form = await newUserForm();
    const user = userEvent.setup();
    await user.type(within(form).getByLabelText("Email"), "asha@example.in");
    await user.type(within(form).getByLabelText("Name"), "Asha");
    await user.type(within(form).getByLabelText("Temporary password"), "temporary password");
    await user.click(within(form).getByRole("button", { name: "Create user" }));
    expect(await within(form).findByRole("alert")).toHaveTextContent("user already exists");
  });

  it("deactivates and unlocks users, but never offers to deactivate yourself", async () => {
    const backend = asAdmin();
    const future = new Date(Date.now() + 600_000).toISOString();
    backend.addUser("asha@example.in", PASSWORD, ["viewer"], { locked_until: future });
    renderApp(testConfig, "/admin");
    const table = await usersTable();
    const asha = (await within(table).findByText("asha@example.in")).closest("tr");
    const root = within(table).getByText("root@example.in").closest("tr");
    if (!asha || !root) throw new Error("rows missing");
    expect(within(root).queryByRole("button", { name: "Deactivate" })).not.toBeInTheDocument();

    const user = userEvent.setup();
    expect(within(asha).getByText("Locked")).toBeInTheDocument();
    await user.click(within(asha).getByRole("button", { name: "Unlock" }));
    expect(await within(asha).findByText("Active")).toBeInTheDocument();
    await user.click(within(asha).getByRole("button", { name: "Deactivate" }));
    expect(await within(asha).findByText("Inactive")).toBeInTheDocument();
  });

  it("edits roles", async () => {
    const backend = asAdmin();
    const asha = backend.addUser("asha@example.in", PASSWORD, ["viewer"]);
    renderApp(testConfig, "/admin");
    const table = await usersTable();
    const row = (await within(table).findByText("asha@example.in")).closest("tr");
    if (!row) throw new Error("row missing");
    const user = userEvent.setup();
    await user.click(within(row).getByRole("button", { name: "Edit roles" }));
    await user.click(within(row).getByLabelText("analyst"));
    await user.click(within(row).getByRole("button", { name: "Save" }));
    expect(await within(row).findByText("analyst")).toBeInTheDocument(); // one badge per role
    expect(within(row).getByText("viewer")).toBeInTheDocument();
    expect(backend.users.get(asha.user_id)?.view.roles).toEqual(["viewer", "analyst"]);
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

  it("filters users by search, role and status", async () => {
    const backend = asAdmin();
    const future = new Date(Date.now() + 600_000).toISOString();
    backend.addUser("asha@example.in", PASSWORD, ["viewer"], { locked_until: future });
    backend.addUser("kabir@example.in", PASSWORD, ["analyst"]);
    renderApp(testConfig, "/admin");
    const table = await usersTable();
    await within(table).findByText("asha@example.in");
    const user = userEvent.setup();
    const emails = () => within(table).queryAllByText(/@example\.in$/).map((e) => e.textContent);

    await user.selectOptions(screen.getByLabelText("Role"), "analyst");
    expect(emails()).toEqual(["kabir@example.in"]);
    await user.selectOptions(screen.getByLabelText("Role"), "");
    await user.click(within(screen.getByRole("radiogroup", { name: "Status" })).getByRole("radio", { name: /Locked/ }));
    expect(emails()).toEqual(["asha@example.in"]);
    await user.click(within(screen.getByRole("radiogroup", { name: "Status" })).getByRole("radio", { name: /All/ }));
    await user.type(screen.getByLabelText("Search users"), "root");
    expect(emails()).toEqual(["root@example.in"]);
  });

});
