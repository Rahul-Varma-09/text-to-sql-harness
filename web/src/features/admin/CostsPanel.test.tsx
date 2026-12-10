import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { describe, expect, it } from "vitest";

import { createApiClient } from "../../api";
import { expectAccessible } from "../../test/axe";
import { testConfig } from "../../test/config";
import { installAuthBackend, renderApp } from "../../test/render";
import { server } from "../../test/server";
import { groupBy, since, type CostReport, type CostRow } from "./CostsPanel";

function row(extra: Partial<CostRow>): CostRow {
  return {
    day: "2026-12-10",
    lane: "L1",
    model: "claude-haiku-5-5",
    user: "u-asha",
    calls: 10,
    input_tokens: 9000,
    output_tokens: 1000,
    billed_cost: "0.30",
    list_cost: "0.30",
    unpriced_calls: 0,
    ...extra,
  };
}

const REPORT: CostReport = {
  start: "2026-12-04",
  end: "2026-12-10",
  currency: "USD",
  rows: [
    row({}),
    row({ lane: "L3", model: "claude-sonnet-5-5", calls: 2, billed_cost: "0.60", list_cost: "0.60" }),
    row({ day: "2026-12-09", user: "system", lane: "background", billed_cost: "0", list_cost: "0.10", unpriced_calls: 1 }),
  ],
  billed_cost: "0.90",
  list_cost: "1.00",
  calls: 22,
  budgets: [
    { scope: "all", budget: "10.00", spent: "0.90", share: 0.09, alerted: [] },
    { scope: "user:u-asha", budget: "1.00", spent: "0.90", share: 0.9, alerted: [0.8] },
  ],
};

async function costsTab() {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("root@example.in", "correct horse battery", ["admin"]));
  const api = createApiClient(testConfig);
  const asked: string[] = [];
  server.use(
    http.get(`*${api.url("admin", "costs")}`, ({ request }) => {
      asked.push(new URL(request.url).searchParams.get("from") ?? "");
      return HttpResponse.json(REPORT);
    }),
  );
  renderApp(testConfig, "/admin");
  const user = userEvent.setup();
  await user.click(await screen.findByRole("tab", { name: "Costs" }));
  return { user, asked };
}

describe("admin: costs", () => {
  it("groups spend by a dimension, most expensive first", () => {
    expect(groupBy(REPORT.rows, "lane").map((g) => [g.key, g.calls, g.list])).toEqual([
      ["L3", 2, 0.6],
      ["L1", 10, 0.3],
      ["background", 10, 0.1],
    ]);
    expect(groupBy(REPORT.rows, "day").map((g) => g.key)).toEqual(["2026-12-10", "2026-12-09"]);
    expect(since(7, new Date("2026-12-10T23:00:00Z"))).toBe("2026-12-04");
  });

  it("shows totals, today's budgets and the spend by lane, model, user and day", async () => {
    await costsTab();
    const lanes = await screen.findByRole("table", { name: "Cost by lane" });
    expect(screen.getByText("2026-12-04 to 2026-12-10").parentElement).toHaveTextContent("Billed$0.90"); // the total tile
    const budgets = screen.getByRole("list", { name: "Budgets" });
    expect(within(budgets).getByRole("meter", { name: "u-asha, today: share of the budget spent" })).toHaveAttribute("aria-valuenow", "0.9");
    const [, top] = within(lanes).getAllByRole("row");
    expect(top).toHaveTextContent("L3");
    expect(top).toHaveTextContent("60%");
    expect(screen.getByRole("table", { name: "Cost by model" })).toHaveTextContent("claude-sonnet-5-5");
    expect(screen.getByRole("table", { name: "Cost by user" })).toHaveTextContent("1 calls without a price");
    expect(screen.getByRole("table", { name: "Cost by day" })).toHaveTextContent("2026-12-09");
    expect(screen.getByRole("table", { name: "Cost by user" })).toHaveTextContent("system");
    await expectAccessible(screen.getByRole("region", { name: "By lane" }));
  });

  it("asks for a longer period", async () => {
    const { user, asked } = await costsTab();
    await screen.findByRole("table", { name: "Cost by lane" });
    await user.click(screen.getByRole("radio", { name: "30 days" }));
    await screen.findByRole("table", { name: "Cost by lane" });
    expect(asked).toHaveLength(2);
    expect(asked[1]).toBe(since(30));
  });
});

describe("admin: costs by name", () => {
  it("names people the user list knows, and leaves system ids as they are", async () => {
    const auth = installAuthBackend(testConfig);
    const me = auth.addUser("root@example.in", "correct horse battery", ["admin"]);
    auth.signIn(me);
    const api = createApiClient(testConfig);
    const report: CostReport = {
      ...REPORT,
      rows: [row({ user: me.user_id }), row({ user: "system" })],
      budgets: [{ scope: `user:${me.user_id}`, budget: "1.00", spent: "0.30", share: 0.3, alerted: [] }],
    };
    server.use(http.get(`*${api.url("admin", "costs")}`, () => HttpResponse.json(report)));
    renderApp(testConfig, "/admin");
    const user = userEvent.setup();
    await user.click(await screen.findByRole("tab", { name: "Costs" }));
    const users = await screen.findByRole("table", { name: "Cost by user" });
    expect(users).toHaveTextContent(me.display_name);
    expect(users).not.toHaveTextContent(me.user_id);
    expect(users).toHaveTextContent("system");
    expect(screen.getByRole("list", { name: "Budgets" })).toHaveTextContent(`${me.display_name}, today`);
  });
});
