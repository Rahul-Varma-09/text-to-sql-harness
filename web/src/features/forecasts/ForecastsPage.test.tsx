import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createMemoryRouter, RouterProvider } from "react-router";
import { describe, expect, it } from "vitest";

import { ConfigProvider } from "../../config";
import { expectAccessible } from "../../test/axe";
import { testConfig } from "../../test/config";
import { BLOCK } from "../../test/forecastsBackend";
import { installAuthBackend, installForecastsBackend, renderApp } from "../../test/render";
import { AnswerBlocks, BlocksProvider, blocksFor, defaultBlocks } from "../chat/blocks";
import type { Turn } from "../chat/useChat";
import { fanChartConfig } from "./FanChart";

const PASSWORD = "correct horse battery";

function signedIn(roles: string[]) {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("asha@example.in", PASSWORD, roles as never));
  const backend = installForecastsBackend(testConfig);
  backend.canScenario = roles.some((r) => ["analyst", "domain_head", "admin"].includes(r));
  return backend;
}

async function chart() {
  return screen.findByRole("region", { name: "Forecast chart" });
}

describe("forecast explorer", () => {
  it("shows the published forecast, its range and how it was chosen", async () => {
    signedIn(["viewer"]);
    const { container } = renderApp(testConfig, testConfig.uiRoutes.forecasts);
    const card = await chart();
    expect(within(card).getByRole("heading", { name: "Weekly revenue: overall" })).toBeInTheDocument();
    const rows = within(card).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(4); // one per forecast week
    expect(within(rows[0] as HTMLElement).getByText("week of 7 Dec 2026")).toBeInTheDocument();
    expect(screen.getByText("Next week")).toBeInTheDocument();
    const chosen = screen.getByRole("region", { name: "How it was chosen" });
    expect(within(chosen).getByText("Beat the baseline")).toBeInTheDocument();
    expect(within(chosen).getByText(/0\.87 against the baseline's 1\.06/)).toBeInTheDocument();
    expect(within(chosen).getByText("87% of past outcomes")).toBeInTheDocument();
    expect(screen.queryByRole("form", { name: "Scenario" })).not.toBeInTheDocument(); // a viewer
    await expectAccessible(container);
  });

  it("flags a series that publishes the baseline, with why", async () => {
    signedIn(["viewer"]);
    renderApp(testConfig, testConfig.uiRoutes.forecasts);
    await chart();
    await userEvent.setup().selectOptions(screen.getByRole("combobox", { name: "Series" }), screen.getByRole("option", { name: /Mysuru \(baseline\)/ }));
    const chosen = screen.getByRole("region", { name: "How it was chosen" });
    expect(within(chosen).getByText("Baseline, flagged")).toBeInTheDocument();
    expect(within(chosen).getByText("no model beat the baseline in backtests")).toBeInTheDocument();
  });

  it("explains a series in plain words", async () => {
    const backend = signedIn(["viewer"]);
    renderApp(testConfig, testConfig.uiRoutes.forecasts);
    await chart();
    await userEvent.setup().click(screen.getByRole("button", { name: "Explain" }));
    expect(await screen.findByText(/80% chance it lands between/)).toBeInTheDocument();
    expect(backend.explained).toEqual([{}]);
  });

  it("runs a what-if scenario for the people who plan", async () => {
    const backend = signedIn(["analyst"]);
    renderApp(testConfig, testConfig.uiRoutes.forecasts);
    await chart();
    const user = userEvent.setup();
    const form = screen.getByRole("form", { name: "Scenario" });
    await user.clear(within(form).getByLabelText("Percent"));
    await user.type(within(form).getByLabelText("Percent"), "10");
    await user.click(within(form).getByRole("button", { name: "Run scenario" }));
    const result = await screen.findByRole("region", { name: "Scenario result" });
    expect(within(result).getByText(/^overall: \+.* over the 4 periods/)).toBeInTheDocument();
    expect(backend.scenarios[0]).toMatchObject({ adjustments: [{ kind: "scale", value: 0.1, segment: {} }] });
    // the scenario joins the chart's table
    expect(within(await chart()).getByRole("columnheader", { name: "Scenario" })).toBeInTheDocument();
    await user.click(within(form).getByRole("button", { name: "Back to published" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "Scenario result" })).not.toBeInTheDocument());
  });

  it("says why nothing is published, and lets an admin run it now", async () => {
    const backend = signedIn(["admin"]);
    backend.published = false;
    backend.canRun = true;
    renderApp(testConfig, testConfig.uiRoutes.forecasts);
    expect(await screen.findByText("No forecasts published yet")).toBeInTheDocument();
    expect(screen.getByText(/isn't certified; a sales Domain Head certifies it first/)).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Run forecasts now" }));
    expect(await chart()).toBeInTheDocument();
    expect(backend.runs).toBe(1);
  });
});

describe("forecast answer block", () => {
  const turn = { id: "t1", answer: null, result: null, query: null, forecast: BLOCK } as unknown as Turn;

  it("comes after the rows when the answer's series is forecast", () => {
    expect(blocksFor(turn).map((b) => b.type)).toEqual(["forecast"]);
    expect(blocksFor({ ...turn, forecast: null }).map((b) => b.type)).toEqual([]);
  });

  it("shows the forecast, its range, the model and a way to the explorer", () => {
    const router = createMemoryRouter(
      [
        {
          path: "*",
          element: (
            <ConfigProvider config={testConfig}>
              <BlocksProvider value={defaultBlocks()}>
                <AnswerBlocks blocks={blocksFor(turn)} />
              </BlocksProvider>
            </ConfigProvider>
          ),
        },
      ],
      { initialEntries: ["/chat"] },
    );
    render(<RouterProvider router={router} />);
    const block = screen.getByRole("region", { name: "Forecast" });
    expect(within(block).getByRole("heading", { name: "Forecast: Weekly revenue, overall" })).toBeInTheDocument();
    expect(within(block).getByText(/^Next week \(week of 7 Dec 2026\)/)).toHaveTextContent(/80% likely between/);
    expect(within(block).getByText(/beat the seasonal baseline in 3 backtests/)).toBeInTheDocument();
    expect(within(block).getByRole("link", { name: "Open in Forecasts" })).toHaveAttribute("href", testConfig.uiRoutes.forecasts);
    expect(within(block).getAllByRole("row")).toHaveLength(5); // header + 4 weeks
  });

  it("flags a baseline forecast", () => {
    const flagged = { ...turn, forecast: { ...BLOCK, fallback: true, model: "seasonal_naive", reason: "a short series" } };
    render(
      <ConfigProvider config={testConfig}>
        <BlocksProvider value={defaultBlocks()}>
          <AnswerBlocks blocks={blocksFor(flagged)} />
        </BlocksProvider>
      </ConfigProvider>,
      { wrapper: ({ children }) => <RouterProvider router={createMemoryRouter([{ path: "*", element: children }])} /> },
    );
    const block = screen.getByRole("region", { name: "Forecast" });
    expect(within(block).getByText("Baseline, flagged")).toBeInTheDocument();
    expect(within(block).getByText(/The seasonal baseline is published: a short series\./)).toBeInTheDocument();
  });
});

describe("fan chart", () => {
  it("draws the history, the dashed forecast joined to it, and nested bands widest first", () => {
    const theme = { series: ["#2a78d6", "#eb6834"], grid: "#eee", text: "#111", muted: "#666", surface: "#fff", font: "" };
    const config = fanChartConfig(
      {
        label: "Weekly revenue",
        format: "currency",
        granularity: "week",
        historyPeriods: ["2026-11-23", "2026-11-30"],
        history: [90, 100],
        periods: ["2026-12-07", "2026-12-14"],
        point: [110, 120],
        intervals: [
          { level: 80, lower: [100, 105], upper: [120, 135] },
          { level: 95, lower: [95, 98], upper: [125, 142] },
        ],
        scenario: { name: "Scenario", point: [121, 132] },
      },
      theme,
      { locale: "en-IN", currency: "INR" },
    );
    const sets = config.data.datasets;
    expect(sets.map((d) => d.label)).toEqual(["95% low", "95% range", "80% low", "80% range", "Actual", "Forecast", "Scenario"]);
    expect(sets[4]?.data).toEqual([90, 100, null, null]);
    expect(sets[5]?.data).toEqual([null, 100, 110, 120]); // starts at the last actual
    expect(sets[1]?.data).toEqual([null, null, 125, 142]);
    expect(sets[1]?.fill).toBe("-1");
    expect(sets[1]?.backgroundColor).toBe("rgba(42, 120, 214, 0.14)"); // the widest band is palest
    expect(sets[5]?.borderDash).toEqual([6, 4]);
  });
});
