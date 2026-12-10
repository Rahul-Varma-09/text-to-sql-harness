/**
 * P4.6 accessibility: axe over every page of the app, rendered whole (shell, navigation and
 * content) the way a signed-in user sees it, and over the chat's answer and its states.
 */
import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, it } from "vitest";

import { answered } from "../test/askBackend";
import { expectAccessible } from "../test/axe";
import { testConfig } from "../test/config";
import {
  installAskBackend,
  installAuthBackend,
  installReviewBackend,
  installSourcesBackend,
  renderApp,
} from "../test/render";
import { sourceView } from "../test/sourcesBackend";

const PASSWORD = "correct horse battery";
const ui = testConfig.uiRoutes;

function signedIn(role: Parameters<ReturnType<typeof installAuthBackend>["addUser"]>[2][number] = "admin") {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser(`${role}@example.in`, PASSWORD, [role]));
  installSourcesBackend(testConfig).add(sourceView("dw_ch", { registered: true, display_name: "Warehouse" }));
  installReviewBackend(testConfig);
  return { auth, ask: installAskBackend(testConfig) };
}

// axe walks the whole page: slower than the unit tier's 1 s per test
describe("pages pass axe", { timeout: 10_000 }, () => {
  it("sign-in", async () => {
    installAuthBackend(testConfig);
    renderApp(testConfig, ui.login);
    await screen.findByRole("button", { name: /sign in/i });
    await expectAccessible();
  });

  it("status", async () => {
    signedIn();
    renderApp(testConfig, ui.status);
    await screen.findByRole("heading", { level: 1 });
    await expectAccessible();
  });

  it("chat, empty", async () => {
    signedIn();
    renderApp(testConfig, ui.chat);
    await screen.findByText("Your conversations will appear here.");
    await expectAccessible();
  });

  it("chat, an answer with its chart, table, query and feedback open", async () => {
    const { ask } = signedIn();
    renderApp(testConfig, ui.chat);
    const user = userEvent.setup();
    ask.next({ kind: "stream", events: answered("s-1", 1) });
    await user.type(await screen.findByRole("textbox", { name: "Ask a question" }), "revenue by city");
    await user.click(screen.getByRole("button", { name: "Send" }));
    const log = screen.getByRole("log", { name: "Conversation" });
    await within(log).findByText("Pune leads revenue.");
    await user.click(within(log).getByText("Data"));
    await user.click(within(log).getByText("Show query"));
    await user.click(within(log).getByRole("button", { name: "Bad answer" }));
    await expectAccessible();
  });

  it("sources", async () => {
    signedIn();
    renderApp(testConfig, ui.sources);
    await screen.findByText("Warehouse");
    await expectAccessible();
  });

  it("catalog, an object open", async () => {
    signedIn("analyst");
    renderApp(testConfig, `${ui.catalog}?source=dw_ch&object=silver.sz_trip`);
    await screen.findByText("One row per delivery trip.");
    await expectAccessible();
  });

  it("review queue", async () => {
    signedIn("data_steward");
    renderApp(testConfig, ui.review);
    await screen.findByRole("heading", { name: "Review queue" });
    await screen.findAllByRole("row");
    await expectAccessible();
  });

  it("admin", async () => {
    const { auth } = signedIn();
    auth.addUser("emp2", PASSWORD, ["viewer"], { display_name: "Asha Patil" });
    renderApp(testConfig, ui.admin);
    await screen.findByText("Asha Patil");
    await expectAccessible();
  });

  it("account", async () => {
    signedIn();
    renderApp(testConfig, ui.account);
    await screen.findByRole("heading", { name: "Profile" });
    await expectAccessible();
  });
});
