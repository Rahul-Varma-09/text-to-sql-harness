import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { createApiClient } from "../../api";
import type { Role } from "../../auth";
import { expectAccessible } from "../../test/axe";
import { testConfig } from "../../test/config";
import { installAuthBackend, renderApp } from "../../test/render";
import { server } from "../../test/server";
import type { ConfigurationView, SettingSpec, SettingView } from "./api";

function setting(
  key: string,
  value: string,
  spec: Partial<SettingSpec> = {},
  extra: Partial<SettingView> = {},
): SettingView {
  return {
    spec: {
      key,
      label: key,
      description: `What ${key} does.`,
      kind: "integer",
      options: [],
      minimum: 0,
      exclusive_minimum: true,
      maximum: null,
      unit: null,
      optional: false,
      ...spec,
    },
    env_value: value,
    saved_value: null,
    running_value: value,
    pending_restart: false,
    changed_by: null,
    changed_at: null,
    ...extra,
  };
}

function view(): ConfigurationView {
  return {
    persistent: true,
    pending_restart: 1,
    categories: [
      {
        id: "display",
        title: "Branding and display",
        description: "What people see.",
        settings: [
          setting("UI_PAGE_SIZE", "25", {
            label: "Page size",
            description: "Rows per page in lists and tables.",
          }),
          setting("UI_CHART_RENDERER", "chartjs", {
            label: "Chart renderer",
            kind: "choice",
            options: ["chartjs", "uplot"],
            minimum: null,
          }),
        ],
      },
      {
        id: "answers",
        title: "Answers",
        description: "Limits of answers.",
        settings: [
          setting(
            "QUERY_MAX_ROWS",
            "10000",
            {
              label: "Max rows",
              description: "The most rows an answer returns.",
            },
            {
              saved_value: "500",
              pending_restart: true,
              changed_by: "Ada",
              changed_at: "2026-12-10T09:30:00Z",
            },
          ),
          setting("QUERY_L2_ENABLED", "true", {
            label: "L2 enabled",
            kind: "boolean",
            minimum: null,
          }),
        ],
      },
    ],
  };
}

function open(roles: Role[] = ["admin"], initial: ConfigurationView = view()) {
  const api = createApiClient(testConfig);
  let state = initial;
  const writes: { key: string; body: unknown; reset: boolean }[] = [];
  const update = (key: string, saved: string | null) => {
    let found: SettingView | undefined;
    state = {
      ...state,
      categories: state.categories.map((c) => ({
        ...c,
        settings: c.settings.map((s) => {
          if (s.spec.key !== key) return s;
          found = {
            ...s,
            saved_value: saved,
            pending_restart: (saved ?? s.env_value) !== s.running_value,
            changed_by: "Ada",
          };
          return found;
        }),
      })),
    };
    return found;
  };
  server.use(
    http.get(`*${api.url("admin", "config")}`, () => HttpResponse.json(state)),
    http.put(
      `*${api.url("admin", "config/:key")}`,
      async ({ params, request }) => {
        const body = (await request.json()) as { value: string };
        writes.push({ key: String(params.key), body, reset: false });
        if (body.value === "0")
          return HttpResponse.json(
            { detail: "UI_PAGE_SIZE: Input should be greater than 0" },
            { status: 422 },
          );
        return HttpResponse.json(update(String(params.key), body.value));
      },
    ),
    http.post(`*${api.url("admin", "config/:key/reset")}`, ({ params }) => {
      writes.push({ key: String(params.key), body: null, reset: true });
      return HttpResponse.json(update(String(params.key), null));
    }),
  );
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("ada@example.in", "correct horse battery", roles));
  renderApp(testConfig, "/configuration");
  return { user: userEvent.setup(), writes };
}

describe("configuration page", () => {
  it("lists categories and shows the first one's settings as cards", async () => {
    open();
    const nav = await screen.findByRole("navigation", { name: "Categories" });
    expect(
      within(nav).getByRole("button", { name: /Branding and display/ }),
    ).toHaveAttribute("aria-current", "page");
    const display = screen.getByRole("region", {
      name: "Branding and display",
    });
    const pageSize = within(display).getByRole("form", { name: "Page size" });
    expect(
      within(pageSize).getByRole("spinbutton", { name: "Page size" }),
    ).toHaveValue(25);
    expect(
      within(pageSize).getByText("Rows per page in lists and tables."),
    ).toBeInTheDocument();
    expect(
      within(display).getByRole("combobox", { name: "Chart renderer" }),
    ).toHaveValue("chartjs");
    expect(
      screen.queryByRole("region", { name: "Answers" }),
    ).not.toBeInTheDocument();
    expect(screen.getByText(/1 setting differs/)).toBeInTheDocument();
    await expectAccessible(document.body);
  });

  it("shows a saved value, who saved it, and that a restart is pending", async () => {
    const { user } = open();
    await user.click(await screen.findByRole("button", { name: /Answers/ }));
    const card = screen.getByRole("form", { name: "Max rows" });
    expect(within(card).getByRole("spinbutton")).toHaveValue(500);
    expect(within(card).getByText("Saved")).toBeInTheDocument();
    expect(within(card).getByText("Restart pending")).toBeInTheDocument();
    expect(within(card).getByText(/Saved by Ada/)).toHaveTextContent(
      ".env: 10000",
    );
    expect(within(card).getByText(/Saved by Ada/)).toHaveTextContent(
      "running: 10000",
    );
  });

  it("saves a changed value and resets a saved one", async () => {
    const { user, writes } = open();
    const card = await screen.findByRole("form", { name: "Page size" });
    const save = within(card).getByRole("button", { name: "Save" });
    expect(save).toBeDisabled();
    const input = within(card).getByRole("spinbutton");
    await user.clear(input);
    await user.type(input, "50");
    await user.click(save);
    expect(
      await within(card).findByText("Restart pending"),
    ).toBeInTheDocument();
    expect(writes).toEqual([
      { key: "UI_PAGE_SIZE", body: { value: "50" }, reset: false },
    ]);

    await user.click(within(card).getByRole("button", { name: "Reset" }));
    expect(await within(card).findByRole("spinbutton")).toHaveValue(25);
    expect(writes.at(-1)).toEqual({
      key: "UI_PAGE_SIZE",
      body: null,
      reset: true,
    });
  });

  it("toggles a switch and shows why a value was refused", async () => {
    const { user, writes } = open();
    await user.click(await screen.findByRole("button", { name: /Answers/ }));
    const l2 = screen.getByRole("form", { name: "L2 enabled" });
    await user.click(within(l2).getByRole("switch", { name: "L2 enabled" }));
    await user.click(within(l2).getByRole("button", { name: "Save" }));
    expect(await within(l2).findByText("Restart pending")).toBeInTheDocument();
    expect(writes[0]).toEqual({
      key: "QUERY_L2_ENABLED",
      body: { value: "false" },
      reset: false,
    });

    await user.click(
      screen.getByRole("button", { name: /Branding and display/ }),
    );
    const pageSize = screen.getByRole("form", { name: "Page size" });
    const input = within(pageSize).getByRole("spinbutton");
    await user.clear(input);
    await user.type(input, "0");
    await user.click(within(pageSize).getByRole("button", { name: "Save" }));
    expect(await within(pageSize).findByRole("alert")).toHaveTextContent(
      "greater than 0",
    );
  });

  it("finds settings across categories", async () => {
    const { user } = open();
    await screen.findByRole("navigation", { name: "Categories" });
    await user.type(
      screen.getByRole("searchbox", { name: "Find a setting" }),
      "rows",
    );
    expect(screen.getByRole("form", { name: "Page size" })).toBeInTheDocument();
    expect(screen.getByRole("form", { name: "Max rows" })).toBeInTheDocument();
    expect(
      screen.queryByRole("form", { name: "Chart renderer" }),
    ).not.toBeInTheDocument();
    await user.clear(screen.getByRole("searchbox", { name: "Find a setting" }));
    await user.type(
      screen.getByRole("searchbox", { name: "Find a setting" }),
      "zzz",
    );
    expect(screen.getByText("No setting matches")).toBeInTheDocument();
  });

  it("warns when saved values won't survive a restart", async () => {
    open(["admin"], { ...view(), persistent: false, pending_restart: 0 });
    expect(
      await screen.findByText(/metadata store is in memory/),
    ).toBeInTheDocument();
  });

  it("is only in the navigation for admins", async () => {
    const auth = installAuthBackend(testConfig);
    auth.signIn(
      auth.addUser("asha@example.in", "correct horse battery", ["analyst"]),
    );
    renderApp(testConfig, testConfig.uiRoutes.status);
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(
      within(nav).queryByRole("link", { name: "Configuration" }),
    ).not.toBeInTheDocument();
  });
});
