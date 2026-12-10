/**
 * Costs (P10.8): LLM spend over the last 7, 30 or 90 days (UTC), from the cost ledger
 * (GET admin/costs, P10.5): totals, today's budgets, and the spend by lane, model, user and day.
 * Every bar has its number beside it, so the tables read without the bars.
 */
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import { Alert, Card, errorText, formatCount, formatPercent, Loading, Meter, ScrollRegion, Segmented, StatTile, table, type Tone } from "../../ui";

export interface CostRow {
  day: string;
  lane: string;
  model: string;
  user: string;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  billed_cost: string;
  list_cost: string;
  unpriced_calls: number;
}

export interface BudgetState {
  scope: string;
  budget: string;
  spent: string;
  share: number;
  alerted: number[];
}

export interface CostReport {
  start: string;
  end: string;
  currency: string;
  rows: CostRow[];
  billed_cost: string;
  list_cost: string;
  calls: number;
  budgets: BudgetState[];
}

type Span = "7" | "30" | "90";
type Dimension = "lane" | "model" | "user" | "day";

interface Group {
  key: string;
  calls: number;
  tokens: number;
  billed: number;
  list: number;
  unpriced: number;
}

export const COSTS_KEY = ["admin", "costs"] as const;

/** The first day of the last ``days`` days, today (UTC) included. */
export function since(days: number, today: Date = new Date()): string {
  const start = new Date(Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate() - (days - 1)));
  return start.toISOString().slice(0, 10);
}

export function groupBy(rows: readonly CostRow[], dimension: Dimension): Group[] {
  const groups = new Map<string, Group>();
  for (const row of rows) {
    const key = row[dimension];
    const g = groups.get(key) ?? { key, calls: 0, tokens: 0, billed: 0, list: 0, unpriced: 0 };
    g.calls += row.calls;
    g.tokens += row.input_tokens + row.output_tokens;
    g.billed += Number(row.billed_cost);
    g.list += Number(row.list_cost);
    g.unpriced += row.unpriced_calls;
    groups.set(key, g);
  }
  const all = [...groups.values()];
  return dimension === "day" ? all.sort((a, b) => b.key.localeCompare(a.key)) : all.sort((a, b) => b.list - a.list || a.key.localeCompare(b.key));
}

function useMoney(currency: string) {
  const { ui } = useConfig();
  const format = new Intl.NumberFormat(ui.defaultLocale, { style: "currency", currency, maximumFractionDigits: 4 });
  return (value: number | string) => format.format(Number(value));
}

/** A user id as the people list names it; ``system`` and service ids stay as they are. */
export type Names = Readonly<Record<string, string>>;

function scopeLabel(scope: string, names: Names): string {
  if (scope === "all") return "Everyone, today";
  const id = scope.replace(/^user:/, "");
  return `${names[id] ?? id}, today`;
}

function budgetTone(share: number): Tone {
  return share >= 1 ? "danger" : share >= 0.8 ? "warning" : "accent";
}

const TITLES: Record<Dimension, string> = { lane: "By lane", model: "By model", user: "By user", day: "By day" };

function Breakdown({ report, dimension, names }: { report: CostReport; dimension: Dimension; names: Names }) {
  const { ui } = useConfig();
  const money = useMoney(report.currency);
  const groups = groupBy(report.rows, dimension);
  const total = groups.reduce((sum, g) => sum + g.list, 0);
  const name = TITLES[dimension];
  return (
    <Card title={name} flush>
      {groups.length === 0 ? (
        <p className="p-4 text-sm text-muted">No model calls in this period.</p>
      ) : (
        <ScrollRegion label={`Cost ${name.toLowerCase()} table`}>
          <table aria-label={`Cost ${name.toLowerCase()}`} className={table.table}>
            <thead className={table.head}>
              <tr>
                <th className={table.th}>{dimension}</th>
                <th className={`${table.th} text-right`}>Calls</th>
                <th className={`${table.th} text-right`}>Tokens</th>
                <th className={`${table.th} text-right`}>Billed</th>
                <th className={`${table.th} text-right`}>At list price</th>
                <th className={`${table.th} w-40`}>Share</th>
              </tr>
            </thead>
            <tbody>
              {groups.map((g) => {
                const share = total ? g.list / total : 0;
                const label = dimension === "user" ? (names[g.key] ?? g.key) : g.key;
                return (
                  <tr key={g.key} className={table.row}>
                    <th scope="row" className={`${table.td} text-left font-normal break-all`}>
                      {label}
                      {g.unpriced > 0 && <span className="block text-xs text-warning">{g.unpriced} calls without a price</span>}
                    </th>
                    <td className={table.num}>{formatCount(g.calls, ui.defaultLocale)}</td>
                    <td className={table.num}>{formatCount(g.tokens, ui.defaultLocale)}</td>
                    <td className={table.num}>{money(g.billed)}</td>
                    <td className={table.num}>{money(g.list)}</td>
                    <td className={table.td}>
                      <div className="flex items-center gap-2">
                        <Meter value={share} label={`${label}: share of the cost at list price`} />
                        <span className="w-10 text-right text-xs tabular-nums text-muted">{formatPercent(share, ui.defaultLocale)}</span>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </ScrollRegion>
      )}
    </Card>
  );
}

export function CostsPanel({ names = {} }: { names?: Names }) {
  const api = useApi();
  const { ui } = useConfig();
  const [span, setSpan] = useState<Span>("7");
  const from = since(Number(span));
  const report = useQuery({
    queryKey: [...COSTS_KEY, span],
    queryFn: () => api.getJson<CostReport>("admin", `costs?${new URLSearchParams({ from })}`),
  });
  const money = useMoney(report.data?.currency ?? "USD");
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <p className="max-w-3xl text-sm text-muted">
          What the model calls cost, from the cost ledger: billed is what was paid (recorded answers cost nothing), list is the same calls at
          list price. Days are UTC.
        </p>
        <Segmented<Span>
          label="Period"
          value={span}
          options={[
            { value: "7", label: "7 days" },
            { value: "30", label: "30 days" },
            { value: "90", label: "90 days" },
          ]}
          onChange={setSpan}
        />
      </div>
      {report.isError && <Alert>{errorText(report.error)}</Alert>}
      {report.isPending && <Loading />}
      {report.data && (
        <>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <StatTile label="Billed" value={money(report.data.billed_cost)} hint={`${report.data.start} to ${report.data.end}`} />
            <StatTile label="At list price" value={money(report.data.list_cost)} />
            <StatTile label="Model calls" value={formatCount(report.data.calls, ui.defaultLocale)} />
            <StatTile
              label="Cost per call"
              value={report.data.calls ? money(Number(report.data.list_cost) / report.data.calls) : "—"}
              hint="at list price"
            />
          </div>
          {report.data.budgets.length > 0 && (
            <Card title="Today's budgets" flush>
              <ul aria-label="Budgets" className="divide-y divide-border">
                {report.data.budgets.map((b) => (
                  <li key={b.scope} className="grid grid-cols-[minmax(8rem,14rem)_1fr_auto] items-center gap-3 px-4 py-2.5 text-sm">
                    <span className="truncate text-fg">{scopeLabel(b.scope, names)}</span>
                    <Meter value={b.share} tone={budgetTone(b.share)} label={`${scopeLabel(b.scope, names)}: share of the budget spent`} />
                    <span className="text-right text-xs tabular-nums text-muted">
                      {money(b.spent)} of {money(b.budget)} ({formatPercent(b.share, ui.defaultLocale)})
                    </span>
                  </li>
                ))}
              </ul>
            </Card>
          )}
          <div className="grid gap-4 xl:grid-cols-2">
            <Breakdown report={report.data} dimension="lane" names={names} />
            <Breakdown report={report.data} dimension="model" names={names} />
          </div>
          <Breakdown report={report.data} dimension="user" names={names} />
          <Breakdown report={report.data} dimension="day" names={names} />
        </>
      )}
    </div>
  );
}
