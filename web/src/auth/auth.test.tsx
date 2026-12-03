import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { testConfig } from "../test/config";
import { renderApp, installAuthBackend } from "../test/render";
import { AuthSession, RENEW_AT } from "./session";

const PASSWORD = "correct horse battery";

async function signInThroughTheForm(email: string, password = PASSWORD) {
  const user = userEvent.setup();
  await user.type(await screen.findByLabelText("Email"), email);
  await user.type(screen.getByLabelText("Password"), password);
  await user.click(screen.getByRole("button", { name: "Sign in" }));
  return user;
}

describe("sign-in", () => {
  it("sends anonymous visitors to login, then back where they were going", async () => {
    const backend = installAuthBackend(testConfig);
    backend.addUser("asha@example.in", PASSWORD, ["viewer"]);
    const { router } = renderApp(testConfig, "/status");
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(testConfig.uiRoutes.login);

    await signInThroughTheForm("asha@example.in");
    expect(await screen.findByRole("heading", { name: "Status" })).toBeInTheDocument();
    expect(router.state.location.pathname).toBe("/status");
  });

  it("titles the login page from config too", async () => {
    installAuthBackend(testConfig);
    renderApp(testConfig, "/login");
    await screen.findByRole("button", { name: "Sign in" });
    expect(document.title).toBe(testConfig.ui.appTitle);
  });

  it("says only that the credentials are wrong", async () => {
    const backend = installAuthBackend(testConfig);
    backend.addUser("asha@example.in", PASSWORD, ["viewer"]);
    renderApp(testConfig, "/login");
    await signInThroughTheForm("asha@example.in", "wrong password!");
    expect(await screen.findByRole("alert")).toHaveTextContent("Invalid email or password.");
  });

  it("explains rate limiting", async () => {
    const backend = installAuthBackend(testConfig);
    backend.rateLimited = true;
    renderApp(testConfig, "/login");
    await signInThroughTheForm("asha@example.in");
    expect(await screen.findByRole("alert")).toHaveTextContent("Too many attempts");
  });

  it("signs in silently from the refresh cookie", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(backend.addUser("asha@example.in", PASSWORD, ["viewer"]));
    renderApp(testConfig, "/status");
    expect(await screen.findByRole("heading", { name: "Status" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Sign in" })).not.toBeInTheDocument();
    expect(backend.refreshCalls).toBe(1);
  });

  it("signs out back to the login page", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(backend.addUser("asha@example.in", PASSWORD, ["viewer"]));
    renderApp(testConfig, "/status");
    await userEvent.setup().click(await screen.findByRole("button", { name: "Sign out" }));
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
    expect(backend.sessionUser).toBeNull();
  });
});

describe("token renewal", () => {
  it("renews an expired access token and retries the request", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(backend.addUser("root@example.in", PASSWORD, ["admin"]));
    const { router } = renderApp(testConfig, "/status");
    await screen.findByRole("heading", { name: "Status" });
    backend.expireAccessTokens();
    await router.navigate(testConfig.uiRoutes.admin);
    const users = await screen.findByRole("region", { name: "Users" });
    expect(await within(users).findByText("root@example.in")).toBeInTheDocument();
    expect(backend.refreshCalls).toBe(2); // silent sign-in, then the 401 renewal
  });

  it("shares one refresh between concurrent callers", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(backend.addUser("asha@example.in", PASSWORD, ["viewer"]));
    const session = new AuthSession(testConfig);
    const results = await Promise.all([session.renew(), session.renew(), session.renew()]);
    expect(results).toEqual([true, true, true]);
    expect(backend.refreshCalls).toBe(1);
    session.dispose();
  });

  it("retries without refreshing when the token was already renewed", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(backend.addUser("asha@example.in", PASSWORD, ["viewer"]));
    const session = new AuthSession(testConfig);
    await session.renew();
    const stale = session.getToken();
    await session.renew(); // someone else renewed meanwhile
    expect(await session.renew(stale)).toBe(true);
    expect(backend.refreshCalls).toBe(2);
    session.dispose();
  });

  it("schedules renewal before the access token expires", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(backend.addUser("asha@example.in", PASSWORD, ["viewer"]));
    const timers = vi.spyOn(globalThis, "setTimeout");
    const session = new AuthSession(testConfig);
    await session.renew();
    expect(timers).toHaveBeenCalledWith(expect.any(Function), 900 * 1000 * RENEW_AT);
    session.dispose();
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

describe("must change password", () => {
  it("holds the user on the account page until they change it", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(
      backend.addUser("new@example.in", "temporary pass", ["viewer"], { must_change_password: true }),
    );
    const { router } = renderApp(testConfig, "/chat");
    expect(await screen.findByText("Choose a new password before you continue.")).toBeInTheDocument();
    expect(router.state.location.pathname).toBe(testConfig.uiRoutes.account);

    const user = userEvent.setup();
    await user.type(screen.getByLabelText("Current password"), "temporary pass");
    await user.type(screen.getByLabelText("New password"), "brand new password");
    await user.type(screen.getByLabelText("Confirm new password"), "brand new password");
    await user.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByRole("heading", { name: "Status" })).toBeInTheDocument();
  });

  it("checks the new password locally first", async () => {
    const backend = installAuthBackend(testConfig);
    backend.signIn(backend.addUser("asha@example.in", PASSWORD, ["viewer"]));
    renderApp(testConfig, "/account");
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Current password"), PASSWORD);
    await user.type(screen.getByLabelText("New password"), "short");
    await user.type(screen.getByLabelText("Confirm new password"), "short");
    await user.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      `Use at least ${testConfig.auth.passwordMinLength} characters.`,
    );
    await waitFor(() => expect(backend.users.size).toBe(1));
  });
});
