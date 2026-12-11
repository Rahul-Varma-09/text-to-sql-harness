import { describe, expect, it } from "vitest";

import { boardTask } from "../../test/governanceBackend";
import { duration, kindName, lanes, stats, ticks } from "./roster";

const HOUR = 3_600_000;
const NOW = Date.parse("2026-12-11T12:00:00Z");
const at = (msAgo: number) => new Date(NOW - msAgo).toISOString();

const AGENTS = [
  { kind: "agent.analyst", name: "Analyst" },
  { kind: "agent.growth_advisor", name: "Growth Advisor" },
];

describe("timeline layout", () => {
  it("puts each agent's tasks in its lane and stacks only the ones that overlap", () => {
    const tasks = [
      boardTask("a", { submitted_at: at(3 * HOUR), started_at: at(3 * HOUR), finished_at: at(2 * HOUR), status: "succeeded" }),
      boardTask("b", { submitted_at: at(2.5 * HOUR), started_at: at(2.5 * HOUR), finished_at: at(HOUR), status: "failed" }),
      boardTask("c", { submitted_at: at(0.5 * HOUR), started_at: at(0.4 * HOUR), finished_at: null, status: "running" }),
      boardTask("old", { submitted_at: at(30 * HOUR), started_at: at(30 * HOUR), finished_at: at(29 * HOUR), status: "succeeded" }),
      boardTask("x", { kind: "insights.sweep", submitted_at: at(HOUR), started_at: at(HOUR), finished_at: at(0.9 * HOUR) }),
    ];
    const placed = lanes(tasks, AGENTS, NOW - 6 * HOUR, NOW);
    expect(placed.map((l) => l.name)).toEqual(["Analyst", "Growth Advisor", "Insights.sweep"]);
    const analyst = placed[0];
    expect(analyst?.rows.map((r) => r.map((b) => b.task.task_id))).toEqual([["a", "c"], ["b"]]);
    const running = analyst?.rows[0]?.[1];
    expect(running?.open).toBe(true);
    expect(running?.endAt).toBe(NOW);
    expect(placed[1]?.rows).toEqual([]);
  });

  it("chooses round ticks across the window", () => {
    expect(ticks(NOW - 6 * HOUR, NOW).map((t) => new Date(t).toISOString().slice(11, 16))).toEqual([
      "06:00",
      "07:00",
      "08:00",
      "09:00",
      "10:00",
      "11:00",
      "12:00",
    ].filter((_, i, all) => all.length <= 7 && i >= 0));
    expect(ticks(NOW - HOUR, NOW).length).toBeLessThanOrEqual(7);
  });

  it("sums an agent's work in the window", () => {
    const tasks = [
      boardTask("a", { submitted_at: at(3 * HOUR), started_at: at(3 * HOUR), finished_at: at(3 * HOUR - 60_000), status: "succeeded" }),
      boardTask("b", { submitted_at: at(2 * HOUR), started_at: at(2 * HOUR), finished_at: at(2 * HOUR - 180_000), status: "failed" }),
      boardTask("c", { submitted_at: at(HOUR), started_at: null, finished_at: null, status: "queued" }),
      boardTask("d", { submitted_at: at(10 * HOUR), started_at: at(10 * HOUR), finished_at: at(9 * HOUR), status: "succeeded" }),
    ];
    const s = stats(tasks, NOW - 6 * HOUR);
    expect(s).toMatchObject({ running: 0, queued: 1, finished: 2, succeeded: 1, failed: 1, medianMs: 60_000 });
    expect(s.lastAt).toBe(NOW - HOUR);
  });

  it("names kinds and durations for people", () => {
    expect(kindName("agent.metadata_steward")).toBe("Metadata steward");
    expect([duration(42_000), duration(125_000), duration(2 * HOUR + 60_000)]).toEqual(["42s", "2m 5s", "2h 1m"]);
  });
});
