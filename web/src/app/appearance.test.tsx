import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it } from "vitest";

import { ROLES } from "../auth";
import { testConfig } from "../test/config";
import { installAuthBackend, renderApp } from "../test/render";
import { setAppearance } from "./appearance";

function signedIn() {
  const backend = installAuthBackend(testConfig);
  backend.signIn(backend.addUser("all@example.in", "x".repeat(12), [...ROLES]));
}

const mode = () => document.documentElement.dataset.mode;

describe("appearance", () => {
  afterEach(() => setAppearance("system"));

  it("switches between light, dark and the system setting, and remembers it", async () => {
    signedIn();
    renderApp(testConfig, testConfig.uiRoutes.status);
    const user = userEvent.setup();
    const appearance = await screen.findByRole("radiogroup", { name: "Appearance" });
    expect(within(appearance).getByRole("radio", { name: "System" })).toHaveAttribute("aria-checked", "true");
    expect(mode()).toBeUndefined(); // System: the OS decides

    await user.click(within(appearance).getByRole("radio", { name: "Dark" }));
    expect(mode()).toBe("dark");
    expect(localStorage.getItem("t2s.appearance")).toBe("dark");
    expect(within(appearance).getByRole("radio", { name: "Dark" })).toHaveAttribute("aria-checked", "true");

    await user.click(within(appearance).getByRole("radio", { name: "Light" }));
    expect(mode()).toBe("light");
    await user.click(within(appearance).getByRole("radio", { name: "System" }));
    expect(mode()).toBeUndefined();
    expect(localStorage.getItem("t2s.appearance")).toBe("system");
  });

  it("is also on the account page, in step with the top bar", async () => {
    signedIn();
    renderApp(testConfig, testConfig.uiRoutes.account);
    const user = userEvent.setup();
    const theme = await screen.findByRole("radiogroup", { name: "Theme" });
    await user.click(within(theme).getByRole("radio", { name: "Dark" }));
    expect(mode()).toBe("dark");
    const bar = screen.getByRole("radiogroup", { name: "Appearance" });
    expect(within(bar).getByRole("radio", { name: "Dark" })).toHaveAttribute("aria-checked", "true");
  });
});
