/**
 * P4.6 responsive shell: on a narrow screen the navigation is a drawer behind a Menu button,
 * the chat's history sits above the conversation, and each is rendered once.
 */
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { expectAccessible } from "../test/axe";
import { testConfig } from "../test/config";
import { installAskBackend, installAuthBackend, installSourcesBackend, renderApp } from "../test/render";
import { sourceView } from "../test/sourcesBackend";

/** A phone-width screen: every ``min-width`` query fails. */
function narrowScreen() {
  vi.stubGlobal(
    "matchMedia",
    (query: string) =>
      ({
        matches: !query.includes("min-width"),
        media: query,
        addEventListener: () => {},
        removeEventListener: () => {},
      }) as unknown as MediaQueryList,
  );
}

beforeEach(() => {
  narrowScreen();
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("admin@example.in", "correct horse battery", ["admin"]));
  installSourcesBackend(testConfig).add(sourceView("dw_ch", { registered: true, display_name: "Warehouse" }));
  installAskBackend(testConfig);
});
afterEach(() => vi.unstubAllGlobals());

const menuButton = () => screen.getByRole("button", { name: "Menu" });

describe("on a narrow screen", { timeout: 10_000 }, () => {
  it("hides the navigation behind a menu button", async () => {
    renderApp(testConfig, testConfig.uiRoutes.chat);
    await screen.findByRole("heading", { name: "Chat" });
    expect(screen.queryByRole("navigation", { name: "Main" })).not.toBeInTheDocument();
    expect(menuButton()).toHaveAttribute("aria-expanded", "false");
    await expectAccessible();
  });

  it("opens the menu as a dialog, focuses it, and closes on Escape with focus back", async () => {
    const user = userEvent.setup();
    renderApp(testConfig, testConfig.uiRoutes.chat);
    await user.click(await screen.findByRole("button", { name: "Menu" }));
    const dialog = screen.getByRole("dialog", { name: "Menu" });
    expect(menuButton()).toHaveAttribute("aria-expanded", "true");
    expect(within(dialog).getByRole("navigation", { name: "Main" })).toBeInTheDocument();
    expect(dialog).toContainElement(document.activeElement as HTMLElement);
    expect(document.querySelector("main")?.closest("[inert]")).not.toBeNull(); // page behind is out of reach
    await expectAccessible();
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    expect(document.querySelector("main")?.closest("[inert]")).toBeNull();
    expect(menuButton()).toHaveFocus();
  });

  it("closes the menu when a link is followed, or with its close button", async () => {
    const user = userEvent.setup();
    const { router } = renderApp(testConfig, testConfig.uiRoutes.chat);
    await user.click(await screen.findByRole("button", { name: "Menu" }));
    await user.click(within(screen.getByRole("dialog")).getByRole("link", { name: "Sources" }));
    await waitFor(() => expect(router.state.location.pathname).toBe(testConfig.uiRoutes.sources));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await user.click(menuButton());
    await user.click(screen.getByRole("button", { name: "Close menu" }));
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("puts the chat history above the conversation, once", async () => {
    renderApp(testConfig, testConfig.uiRoutes.chat);
    await screen.findByText("Past conversations");
    expect(screen.getAllByRole("navigation", { name: "Conversation history" })).toHaveLength(1);
  });
});

describe("on a wide screen", () => {
  it("shows the navigation beside the content, with no menu button", async () => {
    vi.unstubAllGlobals(); // jsdom has no matchMedia: wide by default
    renderApp(testConfig, testConfig.uiRoutes.chat);
    await screen.findByRole("heading", { name: "Chat" });
    expect(screen.getByRole("navigation", { name: "Main" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Menu" })).not.toBeInTheDocument();
    expect(screen.queryByText("Past conversations")).not.toBeInTheDocument();
    expect(screen.getAllByRole("navigation", { name: "Conversation history" })).toHaveLength(1);
  });
});
