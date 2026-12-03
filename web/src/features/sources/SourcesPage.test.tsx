import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import type { Role } from "../../auth";
import { configWith, testConfig } from "../../test/config";
import { installAuthBackend, installSourcesBackend, renderApp } from "../../test/render";
import { ingestRun, sourceView } from "../../test/sourcesBackend";

const PASSWORD = "correct horse battery";
const FAST = configWith({ pollIntervalMs: 20 });

function signedIn(roles: Role[], config = testConfig) {
  const auth = installAuthBackend(config);
  auth.signIn(auth.addUser("dev@example.in", PASSWORD, roles));
  return installSourcesBackend(config);
}

const card = (name: string) => screen.findByRole("article", { name });

describe("sources page", () => {
  it("shows each source's state and its last run", async () => {
    const backend = signedIn(["data_engineer"]);
    backend.add(sourceView("dw_ch", { registered: true, display_name: "Warehouse", last_run: ingestRun("dw_ch") }));
    backend.add(sourceView("ops_ch"));
    backend.add(
      sourceView("old_pg", { configured: false, registered: true, adapter: null, host: null, secure: null }),
    );
    renderApp(testConfig, testConfig.uiRoutes.sources);

    const warehouse = await card("Warehouse");
    expect(within(warehouse).getByText("succeeded")).toBeInTheDocument();
    expect(within(warehouse).getByText("harness_ro@ch.internal:8123 · silver, bronze")).toBeInTheDocument();
    const stats = within(warehouse).getByLabelText("Last run of dw_ch");
    expect(within(stats).getByText("objects").nextSibling).toHaveTextContent("134");
    expect(within(stats).getByText("unreadable objects").nextSibling).toHaveTextContent("2");
    expect(within(warehouse).getByRole("link", { name: "Browse catalog" })).toHaveAttribute(
      "href",
      `${testConfig.uiRoutes.catalog}?source=dw_ch`,
    );
    expect(within(await card("ops_ch")).getByText("not registered")).toBeInTheDocument();
    const old = await card("old_pg");
    expect(within(old).getByText("not configured")).toBeInTheDocument();
    expect(within(old).queryByRole("button")).not.toBeInTheDocument();
  });

  it("registers a configured source", async () => {
    const backend = signedIn(["admin"]);
    backend.add(sourceView("dw_ch"));
    renderApp(testConfig, testConfig.uiRoutes.sources);
    const form = await screen.findByRole("form", { name: "Register dw_ch" });
    const user = userEvent.setup();
    const name = within(form).getByLabelText("Display name");
    await user.clear(name);
    await user.type(name, "Warehouse");
    await user.click(within(form).getByRole("button", { name: "Register" }));
    const registered = await card("Warehouse");
    expect(within(registered).getByText("never run")).toBeInTheDocument();
    expect(backend.sources.get("dw_ch")?.registered).toBe(true);
  });

  it("tests the connection and shows the scrubbed result", async () => {
    const backend = signedIn(["data_engineer"]);
    backend.add(sourceView("dw_ch", { registered: true }));
    backend.connection = { ok: false, detail: "ConnectionError: refused by ***", latency_ms: 3 };
    renderApp(testConfig, testConfig.uiRoutes.sources);
    const user = userEvent.setup();
    await user.click(within(await card("dw_ch")).getByRole("button", { name: "Test connection" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Connection failed: ConnectionError: refused by *** (3 ms)",
    );
  });

  it("runs ingestion in the request and shows the new run", async () => {
    const backend = signedIn(["data_engineer"]);
    backend.add(sourceView("dw_ch", { registered: true }));
    renderApp(testConfig, testConfig.uiRoutes.sources);
    const user = userEvent.setup();
    const source = await card("dw_ch");
    expect(within(source).getByText("never run")).toBeInTheDocument();
    await user.click(within(source).getByRole("button", { name: "Re-run all objects" }));
    expect(await within(source).findByText("succeeded")).toBeInTheDocument();
    expect(backend.runs).toEqual([{ sourceId: "dw_ch", force: true }]);
  });

  it("follows a queued run until a worker reports it", async () => {
    const backend = signedIn(["data_engineer"], FAST);
    backend.add(sourceView("dw_ch", { registered: true, last_run: ingestRun("dw_ch", { run_id: "run-old" }) }));
    backend.mode = "queued";
    renderApp(FAST, FAST.uiRoutes.sources);
    const user = userEvent.setup();
    const source = await card("dw_ch");
    await user.click(within(source).getByRole("button", { name: "Run ingestion" }));
    expect(await within(source).findByText("queued")).toBeInTheDocument();
    expect(within(source).getByRole("button", { name: "Run ingestion" })).toBeDisabled();

    backend.finishQueued("dw_ch"); // the page keeps polling and picks the new run up
    await waitFor(() => expect(within(source).queryByText("queued")).not.toBeInTheDocument());
    expect(within(source).getByText("succeeded")).toBeInTheDocument();
    expect(within(source).getByRole("button", { name: "Run ingestion" })).toBeEnabled();
  });

  it("is only in the navigation for engineers and admins", async () => {
    signedIn(["analyst"]);
    renderApp(testConfig, testConfig.uiRoutes.status);
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(within(nav).queryByRole("link", { name: "Sources" })).not.toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Catalog" })).toBeInTheDocument();
  });

  it("filters sources by search and status", async () => {
    const backend = signedIn(["data_engineer"]);
    backend.add(sourceView("dw_ch", { registered: true, display_name: "Warehouse", last_run: ingestRun("dw_ch") }));
    backend.add(sourceView("ops_ch"));
    backend.add(sourceView("old_pg", { configured: false, adapter: null, host: null, secure: null }));
    renderApp(testConfig, testConfig.uiRoutes.sources);
    await card("Warehouse");
    const user = userEvent.setup();
    const show = screen.getByRole("radiogroup", { name: "Show" });
    await user.click(within(show).getByRole("radio", { name: /Needs attention/ }));
    expect(screen.getByRole("article", { name: "old_pg" })).toBeInTheDocument();
    expect(screen.queryByRole("article", { name: "Warehouse" })).not.toBeInTheDocument();

    await user.click(within(show).getByRole("radio", { name: /All/ }));
    await user.type(screen.getByLabelText("Search sources"), "ops");
    expect(screen.getAllByRole("article").map((a) => a.getAttribute("aria-label"))).toEqual(["ops_ch"]);
    await user.clear(screen.getByLabelText("Search sources"));
    await user.type(screen.getByLabelText("Search sources"), "nothing like it");
    expect(screen.getByText("No source matches")).toBeInTheDocument();
  });

});
