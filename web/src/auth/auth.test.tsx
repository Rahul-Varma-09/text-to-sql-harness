import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";

import { testConfig } from "../test/config";
import { renderApp, installAuthBackend } from "../test/render";
import { AuthSession } from "./session";

const PASSWORD = "correct horse battery";

async function signInThroughTheForm(userId: string, password = PASSWORD) {
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText("User ID"), userId);
  await user.type(screen.getByLabelText("Password"), password);
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  return user;
}

describe("sign-in", () => {
  it("sends anonymous visitors to login, then back where they were going", async () => {
    const backend = installAuthBackend(testConfig);
    backend.addUser("emp10234", PASSWORD, ["viewer"]);
    const { router } = renderApp(testConfig, "/status");
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(testConfig.uiRoutes.login);

    await signInThroughTheForm("emp10234");
    expect(await screen.findByRole("heading", { name: "Status" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/status");
  });

  it("titles the login page from config too", async () => {
    installAuthBackend(testConfig);
    renderApp(testConfig, "/login");
    await screen.findByRole("button", { name: "Sign in" });
    expect(document.title).toBe(testConfig.ui.appTitle);
  });

  it("asks for the enterprise user id, not an email", async () => {
    installAuthBackend(testConfig);
    renderApp(testConfig, "/login");
    const field = await screen.findByLabelText("User ID");
    expect(field).toHaveAttribute("type", "text");
    expect(screen.queryByLabelText("Email")).not.toBeInTheDocument();
  });

  it("shows what the service said about wrong credentials", async () => {
    const backend = installAuthBackend(testConfig);
    backend.addUser("emp10234", PASSWORD, ["viewer"]);
    renderApp(testConfig, "/login");
    await signInThroughTheForm("emp10234", "wrong password!");
    expect(await screen.findByRole("alert")).toHaveTextContent("wrong user id or password");
  });

  it("explains lockout", async () => {
    const backend = installAuthBackend(testConfig);
    backend.rateLimited = true;
    renderApp(testConfig, "/login");
    await signInThroughTheForm("emp10234");
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many attempts");
  });

  it("explains an unreachable sign-in service", async () => {
    const backend = installAuthBackend(testConfig);
    backend.unavailable = true;
    renderApp(testConfig, "/login");
    await signInThroughTheForm("emp10234");
    expect(await screen.findByRole("alert")).toHaveTextContent("sign-in service isn't answering");
  });

  it("picks up the session the cookie carries", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(backend.addUser("emp10234", PASSWORD, ["viewer"]));
    renderApp(testConfig, "/status");
    expect(await screen.findByRole("heading", { name: "Status" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Sign in" })).not.toBeInTheDocument();
    expect(backend.sessionChecks).toBe(1);
  });

  it("signs out back to the login page", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(backend.addUser("emp10234", PASSWORD, ["viewer"]));
    renderApp(testConfig, "/status");
    await userEvent.setup().click(await screen.findByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
    expect(backend.sessionUser).toBeNull();
  });
});

describe("a session that ends", () => {
  it("goes back to login when a request gets 401", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(backend.addUser("root", PASSWORD, ["admin"]));
    const { router } = renderApp(testConfig, "/status");
    await screen.findByRole("heading", { name: "Status" });
    backend.endSession();
    await router.navigate(testConfig.uiRoutes.admin);
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
  });

  it("checks the session once for concurrent callers", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(backend.addUser("emp10234", PASSWORD, ["viewer"]));
    const session = new AuthSession(testConfig);
    expect(await Promise.all([session.check(), session.check(), session.check()])).toEqual([true, true, true]);
    expect(backend.sessionChecks).toBe(1);
    expect(session.getSnapshot().me?.app_roles).toEqual(["viewer"]);
  });
});

describe("role guards", () => {
  it("hides admin from viewers and refuses the page", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(backend.addUser("asha@example.in", PASSWORD, ["viewer"]));
    renderApp(testConfig, "/admin");
    expect(await screen.findByRole("heading", { name: "Not allowed" })).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "Main" });
    expect(within(nav).queryByRole("link", { name: "Admin" })).not.toBeInTheDocument();
    expect(within(nav).getByRole("link", { name: "Chat" })).toBeInTheDocument();
    expect(within(nav).queryByRole("link", { name: "Approvals" })).not.toBeInTheDocument();
  });

  it("shows approvers their page", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(backend.addUser("apu@example.in", PASSWORD, ["approver"]));
    renderApp(testConfig, "/approvals");
    expect(await screen.findByRole("heading", { name: "Approvals" })).toBeInTheDocument();
  });
});

describe("account", () => {
  it("shows the enterprise profile and offers no password change", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(backend.addUser("emp10234", PASSWORD, ["analyst"], { display_name: "Asha Patil" }));
    renderApp(testConfig, testConfig.uiRoutes.account);
    expect(await screen.findByRole("heading", { name: "Account" })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText("emp10234")).toBeInTheDocument());
    expect(screen.getByText("Mumbai")).toBeInTheDocument();
    expect(screen.queryByLabelText(/password/i)).not.toBeInTheDocument();
  });
});
