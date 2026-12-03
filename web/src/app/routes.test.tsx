import { screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { ROLES } from "../auth";
import { configWith, testConfig } from "../test/config";
import { renderApp, installAuthBackend } from "../test/render";

/** Signs in a user holding every role, so only feature flags decide what shows. */
function signedInWithAllRoles(config = testConfig) {
  const backend = installAuthBackend(config);
  backend.signIn(backend.addUser("all@example.in", "x".repeat(12), [...ROLES]));
  return backend;
}

describe("feature-flag routing", () => {
  it("serves an enabled feature at its configured path", async () => {
    const config = configWith({ features: ["chat"] });
    signedInWithAllRoles(config);
    renderApp(config, "/chat");
    expect(await screen.findByRole("heading", { name: "Chat" })).toBeInTheDocument();
  });

  it("does not route to a disabled feature", async () => {
    const config = configWith({ features: ["review"] });
    signedInWithAllRoles(config);
    renderApp(config, "/chat");
    expect(await screen.findByRole("heading", { name: "Page not found" })).toBeInTheDocument();
  });

  it("uses the path from UI_ROUTE_*, not a literal", async () => {
    const config = configWith({ features: ["insights"], uiRoutes: { insights: "/findings" } });
    signedInWithAllRoles(config);
    renderApp(config, "/findings");
    expect(await screen.findByRole("heading", { name: "Insights" })).toBeInTheDocument();
  });

  it("shows only enabled features in the nav", async () => {
    const config = configWith({ features: ["chat", "insights"] });
    signedInWithAllRoles(config);
    renderApp(config, "/status");
    const nav = await screen.findByRole("navigation", { name: "Main" });
    const links = Array.from(nav.querySelectorAll("a")).map((a) => a.textContent);
    expect(links).toEqual(["Chat", "Insights", "Status"]); // the account link is in the top bar
  });

  it("sends home to chat when chat is enabled", async () => {
    signedInWithAllRoles();
    const { router } = renderApp(testConfig, "/");
    expect(await screen.findByRole("heading", { name: "Chat" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(testConfig.uiRoutes.chat);
  });

  it("sends home to the status page when chat is off", async () => {
    const config = configWith({ features: ["review"] });
    signedInWithAllRoles(config);
    const { router } = renderApp(config, "/");
    expect(await screen.findByRole("heading", { name: "Status" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(config.uiRoutes.status);
  });
});

describe("status page", () => {
  it("shows API health and the runtime config", async () => {
    signedInWithAllRoles();
    renderApp(testConfig, "/status");
    const health = await screen.findByLabelText("API health");
    expect(health).toHaveTextContent('"status": "ok"');
    expect(screen.getByLabelText("Runtime config")).toHaveTextContent(testConfig.app.name);
  });

  it("says so when the API is down", async () => {
    signedInWithAllRoles();
    const { server } = await import("../test/server");
    const { http, HttpResponse } = await import("msw");
    server.use(http.get("*/api/v1/health", () => HttpResponse.error()));
    renderApp(testConfig, "/status");
    expect(await screen.findByRole("alert")).toHaveTextContent("API unreachable");
  });

  it("titles the document from config", async () => {
    signedInWithAllRoles();
    renderApp(testConfig, "/status");
    await screen.findByRole("heading", { name: "Status" });
    expect(document.title).toBe(testConfig.ui.appTitle);
  });
});
