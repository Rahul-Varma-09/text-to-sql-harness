/**
 * The built-in answer blocks and chart renderers, and how a chat turn becomes blocks.
 * Later kinds register here too: the forecast (P8.8) and the agent plan of an L3 answer (P9.9).
 */
import type { Turn } from "../useChat";
import { ChartBlock, type ChartData } from "./ChartBlock";
import { NarrativeBlock, type NarrativeData } from "./NarrativeBlock";
import { QueryBlock, type QueryData } from "./QueryBlock";
import { TableBlock, type TableData } from "./TableBlock";
import { chartJsRenderer } from "./charts/chartjs";
import { ChartRendererRegistry } from "./charts/registry";
import { NoRows } from "../states";
import type { ForecastBlockData } from "../../forecasts/api";
import { ForecastBlock } from "../../forecasts/ForecastBlock";
import { AgentPlanBlock, type AgentPlanData } from "../../agents/AgentPlanBlock";
import { fieldsFor } from "./format";
import { BlockRegistry, type AnswerBlock, type Blocks } from "./registry";

export { AnswerBlocks, BlockRegistry, BlocksProvider, FallbackBlock, useBlocks } from "./registry";
export type { AnswerBlock, BlockProps, Blocks } from "./registry";
export { ChartRendererRegistry } from "./charts/registry";
export type { ChartHandle, ChartRenderer, ChartTheme } from "./charts/registry";

export function defaultBlocks(): Blocks {
  return {
    blocks: new BlockRegistry()
      .register<NarrativeData>("narrative", NarrativeBlock)
      .register<ChartData>("chart", ChartBlock)
      .register<TableData>("table", TableBlock)
      .register<QueryData>("query", QueryBlock)
      .register<ForecastBlockData>("forecast", ForecastBlock)
      .register<AgentPlanData>("agent_plan", AgentPlanBlock)
      .register<Record<string, never>>("no_rows", NoRows),
    charts: new ChartRendererRegistry().register(chartJsRenderer),
  };
}

const DRAWN = new Set(["kpi", "bar", "line"]);

/** A turn's blocks in reading order: the answer, how it was investigated (an L3 answer), its
 * chart, the rows, the series' forecast (when the answer shows a series that is forecast),
 * then the query. */
export function blocksFor(turn: Turn): AnswerBlock[] {
  const blocks: AnswerBlock[] = [];
  const add = <T>(type: string, data: T) => blocks.push({ id: `${turn.id}:${type}`, type, data });
  if (turn.answer) add<NarrativeData>("narrative", { answer: turn.answer });
  if (turn.investigation) add<AgentPlanData>("agent_plan", { investigation: turn.investigation, run: turn.agent });
  const result = turn.result;
  if (result) {
    const fields = fieldsFor(result.columns, result.fields ?? [], result.chart.y);
    const drawn = DRAWN.has(result.chart.type) && result.rows.length > 0;
    if (drawn) add<ChartData>("chart", { spec: result.chart, fields, rows: result.rows });
    // No rows: say so, instead of an empty table. A single KPI row says it all; a plotted
    // chart keeps its table one click away.
    if (!result.rows.length) add("no_rows", {});
    else if (result.chart.type !== "kpi" || result.rows.length !== 1) {
      add<TableData>("table", { fields, rows: result.rows, truncated: result.truncated, collapsed: drawn });
    }
  }
  if (turn.forecast) add<ForecastBlockData>("forecast", turn.forecast);
  if (turn.query) {
    add<QueryData>("query", { ir: turn.query.ir, via: turn.query.via, changes: turn.query.changes, query: result?.query ?? null });
  }
  return blocks;
}
