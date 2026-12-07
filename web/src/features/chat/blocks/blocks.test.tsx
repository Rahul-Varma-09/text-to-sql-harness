import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ConfigProvider } from "../../../config";
import { SQL, answer, answered } from "../../../test/askBackend";
import { testConfig } from "../../../test/config";
import type { ResultEvent, ResultField } from "../types";
import { chatReducer, type Turn } from "../useChat";
import {
  AnswerBlocks,
  BlockRegistry,
  BlocksProvider,
  ChartRendererRegistry,
  blocksFor,
  defaultBlocks,
  type AnswerBlock,
  type Blocks,
  type ChartRenderer,
} from ".";

/** A renderer that records what it was asked to draw instead of drawing. */
function fakeRenderer(id = "chartjs") {
  const mounts: { description: string; theme: string; canvas: HTMLCanvasElement }[] = [];
  const destroyed = vi.fn();
  const renderer: ChartRenderer = {
    id,
    supports: (kind) => kind === "bar" || kind === "line",
    mount: (canvas, model, theme) => {
      mounts.push({ description: model.description, theme: theme.series.join(","), canvas });
      return Promise.resolve({ destroy: destroyed });
    },
  };
  return { renderer, mounts, destroyed };
}

function withRenderer(renderer: ChartRenderer | null): Blocks {
  const base = defaultBlocks();
  return { blocks: base.blocks, charts: renderer ? new ChartRendererRegistry().register(renderer) : new ChartRendererRegistry() };
}

function show(blocks: readonly AnswerBlock[], registries: Blocks = withRenderer(fakeRenderer().renderer), config = testConfig) {
  return render(
    <ConfigProvider config={config}>
      <BlocksProvider value={registries}>
        <AnswerBlocks blocks={blocks} />
      </BlocksProvider>
    </ConfigProvider>,
  );
}

/** The turn the reducer builds from a fixture event stream. */
function turnFrom(events = answered("s-1", 1)): Turn {
  let state = chatReducer({ sessionId: null, turns: [], opening: { status: "idle" } }, { type: "start", id: "t1", question: "revenue by city" });
  for (const event of events) state = chatReducer(state, { type: "event", id: "t1", event });
  return state.turns[0] as Turn;
}

function withResult(change: (result: ResultEvent) => ResultEvent): Turn {
  return turnFrom(answered("s-1", 1).map((e) => (e.type === "result" ? change(e) : e)));
}

const CITY: ResultField = { name: "customers.city", label: "Customer city", role: "dimension", format: "number", granularity: null };
const REVENUE: ResultField = { name: "orders.revenue", label: "Revenue", role: "metric", format: "currency", granularity: null };

afterEach(() => {
  delete document.documentElement.dataset.mode;
});

describe("a turn's blocks", () => {
  it("come in reading order: answer, chart, rows, query", () => {
    const blocks = blocksFor(turnFrom());
    expect(blocks.map((b) => b.type)).toEqual(["narrative", "chart", "table", "query"]);
    expect(new Set(blocks.map((b) => b.id)).size).toBe(4);
  });

  it("leave out the chart for a table spec and the table for a single KPI", () => {
    const table = withResult((r) => ({ ...r, chart: { ...r.chart, type: "table" } }));
    expect(blocksFor(table).map((b) => b.type)).toEqual(["narrative", "table", "query"]);
    const kpi = withResult((r) => ({ ...r, rows: [[null, 900000]], chart: { ...r.chart, type: "kpi", x: null } }));
    expect(blocksFor(kpi).map((b) => b.type)).toEqual(["narrative", "chart", "query"]);
  });

  it("show only the query while the rows are on their way", () => {
    const streaming = turnFrom(answered("s-1", 1).slice(0, 5));
    expect(blocksFor(streaming).map((b) => b.type)).toEqual(["query"]);
  });
});

describe("the narrative block", () => {
  it("shows the headline and every section", () => {
    show([{ id: "n", type: "narrative", data: { answer: answer("Pune leads revenue.") } }]);
    const article = screen.getByRole("article", { name: "Answer" });
    expect(within(article).getByText("Pune leads revenue.")).toBeInTheDocument();
    expect(within(article).getByRole("heading", { name: "Key findings" })).toBeInTheDocument();
    expect(within(article).getByRole("heading", { name: "How this was calculated" })).toBeInTheDocument();
  });
});

describe("the table block", () => {
  const data = (rows: (string | number | null)[][], extra = {}) => ({ fields: [CITY, REVENUE], rows, truncated: false, collapsed: false, ...extra });

  it("labels columns and formats values in the configured locale and currency", () => {
    show([{ id: "t", type: "table", data: data([["Pune", 600000], [null, 1234.5]]) }]);
    const table = screen.getByRole("table", { name: "Result, 2 rows" });
    expect(within(table).getByRole("columnheader", { name: /Customer city/ })).toBeInTheDocument();
    expect(within(table).getByText("₹6,00,000.00")).toBeInTheDocument();
    expect(within(table).getByText("(no value)")).toBeInTheDocument();
  });

  it("sorts by a metric as numbers", async () => {
    const user = userEvent.setup();
    show([{ id: "t", type: "table", data: data([["A", "9"], ["B", "100"], ["C", "20"]]) }]);
    await user.click(screen.getByRole("button", { name: /Revenue/ }));
    await user.click(screen.getByRole("button", { name: /Revenue/ })); // descending
    const cities = screen.getAllByRole("row").slice(1).map((row) => within(row).getAllByRole("cell")[0]?.textContent);
    expect(cities).toEqual(["B", "C", "A"]);
    expect(screen.getByRole("columnheader", { name: /Revenue/ })).toHaveAttribute("aria-sort", "descending");
  });

  it("pages long results by UI_PAGE_SIZE and flags a cut", async () => {
    const user = userEvent.setup();
    const rows = Array.from({ length: testConfig.ui.pageSize + 3 }, (_, i) => [`City ${i}`, i]);
    show([{ id: "t", type: "table", data: data(rows, { truncated: true }) }]);
    expect(screen.getAllByRole("row")).toHaveLength(testConfig.ui.pageSize + 1);
    expect(screen.getByText("more rows than shown")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getAllByRole("row")).toHaveLength(4);
  });

  it("starts collapsed under a chart", () => {
    const { container } = show([{ id: "t", type: "table", data: data([["Pune", 1]], { collapsed: true }) }]);
    expect(container.querySelector("details")).not.toHaveAttribute("open");
  });
});

describe("the chart block", () => {
  const bar = { spec: turnFrom().result?.chart, fields: [CITY, REVENUE], rows: [["Pune", 600000], ["Mumbai", 300000]] };

  it("hands the configured renderer a model and the theme's colours", async () => {
    const fake = fakeRenderer();
    show([{ id: "c", type: "chart", data: bar }], withRenderer(fake.renderer));
    expect(screen.getByText("Revenue by Customer city")).toBeInTheDocument();
    const canvas = screen.getByRole("img", { name: "Bar chart of Revenue by Customer city: 2 points." });
    expect(canvas).toHaveAttribute("data-renderer", "chartjs");
    await waitFor(() => expect(fake.mounts).toHaveLength(1));
    expect(fake.mounts[0]?.canvas).toBe(canvas);
  });

  it("redraws when the theme changes and lets go of the chart when it goes", async () => {
    const fake = fakeRenderer();
    const view = show([{ id: "c", type: "chart", data: bar }], withRenderer(fake.renderer));
    await waitFor(() => expect(fake.mounts).toHaveLength(1));
    act(() => {
      document.documentElement.dataset.mode = "dark";
    });
    await waitFor(() => expect(fake.mounts).toHaveLength(2));
    expect(fake.destroyed).toHaveBeenCalledTimes(1);
    view.unmount();
    expect(fake.destroyed).toHaveBeenCalledTimes(2);
  });

  it("uses another renderer when the configured one is missing", async () => {
    const fake = fakeRenderer("other");
    show([{ id: "c", type: "chart", data: bar }], withRenderer(fake.renderer));
    await waitFor(() => expect(fake.mounts).toHaveLength(1));
  });

  it("says so when no renderer draws the chart", () => {
    show([{ id: "c", type: "chart", data: bar }], withRenderer(null));
    expect(screen.getByText(/No chart renderer draws bar charts here/)).toBeInTheDocument();
  });

  it("says so when drawing fails", async () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const broken: ChartRenderer = { id: "chartjs", supports: () => true, mount: () => Promise.reject(new Error("boom")) };
    show([{ id: "c", type: "chart", data: bar }], withRenderer(broken));
    expect(await screen.findByText(/The chart couldn't be drawn/)).toBeInTheDocument();
    error.mockRestore();
  });

  it("shows a single value as key figures", () => {
    const kpi = { spec: { ...bar.spec, type: "kpi", x: null }, fields: [REVENUE], rows: [[625000]] };
    show([{ id: "k", type: "chart", data: kpi }]);
    const figures = screen.getByRole("definition");
    expect(figures).toHaveTextContent("₹6.3L");
    expect(figures).toHaveAttribute("title", "₹6,25,000.00");
  });

  it("explains a chart the rows can't make", () => {
    const wrong = { ...bar, spec: { ...bar.spec, x: "customers.region" } };
    show([{ id: "c", type: "chart", data: wrong }]);
    expect(screen.getByText(/can't be drawn as a chart/)).toBeInTheDocument();
  });
});

describe("the query block", () => {
  const ir = turnFrom().query?.ir;
  const data = { ir, via: "generated", changes: [], query: { source_id: "dw_ch", dialect: "clickhouse", statement: SQL } };

  it("shows the SQL that ran, its dialect and source, and copies it", async () => {
    const user = userEvent.setup();
    const writeText = vi.fn(() => Promise.resolve());
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    show([{ id: "q", type: "query", data }]);
    await user.click(screen.getByText("Show query"));
    const panel = screen.getByRole("tabpanel", { name: "SQL" });
    expect(within(panel).getByText(SQL)).toBeInTheDocument();
    expect(within(panel).getByText("clickhouse")).toBeInTheDocument();
    expect(within(panel).getByText("source dw_ch")).toBeInTheDocument();
    await user.click(within(panel).getByRole("button", { name: "Copy the SQL" }));
    expect(writeText).toHaveBeenCalledWith(SQL);
    expect(await within(panel).findByRole("button", { name: "Copied" })).toBeInTheDocument();
  });

  it("shows the semantic query it came from", async () => {
    const user = userEvent.setup();
    show([{ id: "q", type: "query", data: { ...data, via: "merged", changes: ["dimensions: customers.city"] } }]);
    await user.click(screen.getByText("Show query"));
    await user.click(screen.getByRole("tab", { name: "Semantic query" }));
    const panel = screen.getByRole("tabpanel", { name: "Semantic query" });
    expect(within(panel).getByText("orders.revenue")).toBeInTheDocument();
    expect(within(panel).getByText("all dates")).toBeInTheDocument();
    expect(within(panel).getByText(/Built from your previous question: dimensions: customers.city/)).toBeInTheDocument();
  });

  it("offers only the semantic query when no SQL ran", async () => {
    const user = userEvent.setup();
    show([{ id: "q", type: "query", data: { ...data, query: null } }]);
    await user.click(screen.getByText("Show query"));
    expect(screen.queryByRole("tab", { name: "SQL" })).not.toBeInTheDocument();
    expect(screen.getByRole("tabpanel", { name: "Semantic query" })).toBeInTheDocument();
  });
});

describe("the query block, while the answer streams", () => {
  it("switches to the SQL once it arrives with the rows", async () => {
    const user = userEvent.setup();
    const ir = turnFrom().query?.ir;
    const block = (query: unknown) => [{ id: "q", type: "query", data: { ir, via: "generated", changes: [], query } }];
    const view = show(block(null));
    await user.click(screen.getByText("Show query"));
    expect(screen.getByRole("tabpanel", { name: "Semantic query" })).toBeInTheDocument();
    view.rerender(
      <ConfigProvider config={testConfig}>
        <BlocksProvider value={withRenderer(null)}>
          <AnswerBlocks blocks={block({ source_id: "dw_ch", dialect: "clickhouse", statement: SQL })} />
        </BlocksProvider>
      </ConfigProvider>,
    );
    expect(screen.getByRole("tab", { name: "SQL" })).toHaveAttribute("aria-selected", "true");
    expect(screen.getByText(SQL)).toBeInTheDocument();
  });
});

describe("unknown and broken blocks", () => {
  it("fall back to a safe view of their data", async () => {
    const user = userEvent.setup();
    const hostile = { note: "<img src=x onerror=alert(1)>" };
    const { container } = show([{ id: "x", type: "approval_request", data: hostile }]);
    const fallback = screen.getByRole("region", { name: "Unsupported block: approval_request" });
    expect(within(fallback).getByText(/can't show “approval_request” blocks yet/)).toBeInTheDocument();
    await user.click(within(fallback).getByText("Show its data"));
    expect(within(fallback).getByText(/onerror=alert\(1\)/)).toBeInTheDocument(); // as text
    expect(container.querySelector("img")).toBeNull();
  });

  it("keep the rest of the answer when one block throws", () => {
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const Broken = () => {
      throw new Error("bad block");
    };
    const registries = withRenderer(null);
    const blocks = new BlockRegistry().register("broken", Broken);
    for (const type of registries.blocks.types()) blocks.register(type, registries.blocks.get(type) as never);
    show(
      [
        { id: "b", type: "broken", data: { a: 1 } },
        { id: "n", type: "narrative", data: { answer: answer("Still here.") } },
      ],
      { blocks, charts: registries.charts },
    );
    expect(screen.getByText("This part of the answer couldn't be shown.")).toBeInTheDocument();
    expect(screen.getByText("Still here.")).toBeInTheDocument();
    error.mockRestore();
  });
});
