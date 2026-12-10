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
import type { CaseRow, RunDetail, RunListing } from "./api";

function listing(id: string, extra: Partial<RunListing> = {}): RunListing {
  return {
    id,
    kind: "golden",
    set_name: "clickhouse_v1",
    mode: "replay",
    started_at: "2026-12-10T06:42:23Z",
    finished_at: "2026-12-10T06:44:00Z",
    correct: 109,
    total: 110,
    skipped: 0,
    cost: "0",
    tokens_per_answer: 10544,
    sampled: false,
    previous: null,
    regressed: 0,
    fixed: 0,
    ...extra,
  };
}

function caseRow(id: string, correct: boolean, extra: Partial<CaseRow> = {}): CaseRow {
  return {
    id,
    question: `Question ${id}`,
    tags: ["orders"],
    expected: "answered",
    outcome: correct ? "answered" : "clarify",
    lane: "L1",
    correct,
    skipped: false,
    reason: correct ? "" : "ended clarify, expected answered",
    tokens: 12000,
    cost: "0",
    latency_ms: 900,
    ...extra,
  };
}

const LATEST = listing("clickhouse_v1-replay-20261210T064223Z", {
  previous: "clickhouse_v1-replay-20261203T105506Z",
  regressed: 1,
  fixed: 1,
});
const AGENTS = listing("agents_v1-replay-20261209T065834Z", { kind: "agents", set_name: "agents_v1", correct: 5, total: 5 });
const FIRST = listing("clickhouse_v1-replay-20261203T105506Z", { started_at: "2026-12-03T10:55:06Z", correct: 109 });

const DETAIL: RunDetail = {
  run: LATEST,
  summary: {},
  cases: [caseRow("ch-001", true), caseRow("ch-075", false, { question: "Delivery runs from each FC" }), caseRow("ch-090", true)],
  changes: [
    { id: "ch-075", question: "Delivery runs from each FC", change: "regressed", reason: "ended clarify, expected answered" },
    { id: "ch-090", question: "now by customer type", change: "fixed", reason: "25 rows, expected 5" },
  ],
  skills: [{ skill: "query-ir-generation", version: "1.2.0", purpose: "ir_generation", cases: 90, correct: 90 }],
};

function installEvals(runs: RunListing[]) {
  const api = createApiClient(testConfig);
  const asked: string[] = [];
  server.use(
    http.get(`*${api.url("evals", "runs")}`, () => HttpResponse.json(runs)),
    http.get(`*${api.url("evals", "runs/:id")}`, ({ params }) => {
      asked.push(String(params.id));
      const run = runs.find((r) => r.id === params.id);
      if (!run) return HttpResponse.json({ detail: "no eval run" }, { status: 404 });
      return HttpResponse.json(run.id === LATEST.id ? DETAIL : { ...DETAIL, run, changes: [], skills: [], cases: [caseRow("ag-001", true)] });
    }),
  );
  return asked;
}

async function open(roles: Role[] = ["analyst"], runs: RunListing[] = [LATEST, AGENTS, FIRST]) {
  const auth = installAuthBackend(testConfig);
  auth.signIn(auth.addUser("asha@example.in", "correct horse battery", roles));
  const asked = installEvals(runs);
  renderApp(testConfig, "/evals");
  return { user: userEvent.setup(), asked };
}

describe("evals page", () => {
  it("lists runs with their accuracy and what changed since the last", async () => {
    await open();
    const runs = await screen.findByRole("table", { name: "Eval runs" });
    const [, latest, agents, first] = within(runs).getAllByRole("row");
    if (!latest || !agents || !first) throw new Error("expected three runs");
    expect(within(latest).getByText(/\(109\/110\)/)).toBeInTheDocument();
    expect(within(latest).getByText("1 regressed")).toBeInTheDocument();
    expect(within(latest).getByText("1 fixed")).toBeInTheDocument();
    expect(within(agents).getByText("agents")).toBeInTheDocument();
    expect(within(first).getByText("first run")).toBeInTheDocument();
    await expectAccessible(document.body);
  });

  it("opens the newest run: regressions, skill scores and the cases not correct", async () => {
    await open();
    const panel = await screen.findByRole("region", { name: `Run ${LATEST.id}` });
    const changed = await within(panel).findByRole("list", { name: "Changed cases" });
    const [regressed, fixed] = within(changed).getAllByRole("listitem");
    expect(regressed).toHaveTextContent("regressed");
    expect(regressed).toHaveTextContent("Now: ended clarify, expected answered");
    expect(fixed).toHaveTextContent("Before: 25 rows, expected 5");
    expect(within(panel).getByRole("table", { name: "Skill scores" })).toHaveTextContent("query-ir-generation@1.2.0");
    const cases = within(panel).getByRole("table", { name: `Cases of ${LATEST.id}` });
    expect(within(cases).getAllByRole("row")).toHaveLength(2); // the header and the one wrong case
    await expectAccessible(panel);
  });

  it("shows every case on request, and searches them", async () => {
    const { user } = await open();
    const panel = await screen.findByRole("region", { name: `Run ${LATEST.id}` });
    await user.click(await within(panel).findByRole("radio", { name: /^All/ }));
    const cases = within(panel).getByRole("table", { name: `Cases of ${LATEST.id}` });
    expect(within(cases).getAllByRole("row")).toHaveLength(4);
    await user.type(within(panel).getByRole("searchbox", { name: "Search cases" }), "ch-090");
    expect(within(cases).getAllByRole("row")).toHaveLength(2);
  });

  it("filters by kind and opens the run picked", async () => {
    const { user, asked } = await open();
    await screen.findByRole("table", { name: "Eval runs" });
    const kind = screen.getByRole("radiogroup", { name: "Kind" });
    await user.click(within(kind).getByRole("radio", { name: /^Agents/ }));
    expect(await screen.findByRole("region", { name: `Run ${AGENTS.id}` })).toBeInTheDocument();
    await user.click(within(kind).getByRole("radio", { name: /^All/ }));
    await user.click(screen.getByRole("button", { name: "clickhouse_v1", pressed: false }));
    expect(asked).toContain(AGENTS.id);
  });

  it("explains how runs appear when there are none", async () => {
    await open(["admin"], []);
    expect(await screen.findByText("No eval runs yet")).toBeInTheDocument();
  });

  it("is only in the navigation for analysts and admins", async () => {
    const auth = installAuthBackend(testConfig);
    auth.signIn(auth.addUser("asha@example.in", "correct horse battery", ["viewer"]));
    renderApp(testConfig, testConfig.uiRoutes.status);
    const nav = await screen.findByRole("navigation", { name: "Main" });
    expect(within(nav).queryByRole("link", { name: "Evals" })).not.toBeInTheDocument();
  });
});
