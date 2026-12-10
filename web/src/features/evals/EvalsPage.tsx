/**
 * Evals (P10.8): every golden-set and agent run in EVAL_REPORT_DIR, newest first, each compared
 * with the run before it of the same set and mode. Picking a run shows its numbers, the cases
 * that regressed or were fixed since that run, the skill versions it scored, and every case.
 */
import { useQuery } from "@tanstack/react-query";
import { FlaskConical } from "lucide-react";
import { useMemo, useState } from "react";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import {
  Alert,
  Badge,
  Card,
  EmptyState,
  errorText,
  formatCount,
  formatPercent,
  formatTime,
  Loading,
  PageHeader,
  ScrollRegion,
  SearchInput,
  Segmented,
  StatTile,
  subPath,
  table,
  Toolbar,
} from "../../ui";
import { EVALS_KEY, rate, type CaseRow, type RunDetail, type RunKind, type RunListing } from "./api";

type KindFilter = "all" | RunKind;
type CaseFilter = "all" | "wrong";

function accuracy(run: RunListing, locale: string): string {
  return `${formatPercent(rate(run.correct, run.total), locale)} (${run.correct}/${run.total})`;
}

function money(value: string, locale: string): string {
  return new Intl.NumberFormat(locale, { style: "currency", currency: "USD", maximumFractionDigits: 4 }).format(Number(value));
}

function Changes({ run }: { run: RunListing }) {
  if (!run.previous) return <span className="text-subtle">first run</span>;
  if (!run.regressed && !run.fixed) return <span className="text-muted">no change</span>;
  return (
    <span className="inline-flex gap-1">
      {run.regressed > 0 && <Badge tone="danger">{run.regressed} regressed</Badge>}
      {run.fixed > 0 && <Badge tone="success">{run.fixed} fixed</Badge>}
    </span>
  );
}

function RunsTable({ runs, selected, onSelect }: { runs: RunListing[]; selected: string | null; onSelect: (id: string) => void }) {
  const { ui } = useConfig();
  const locale = ui.defaultLocale;
  return (
    <ScrollRegion label="Eval runs table">
      <table aria-label="Eval runs" className={table.table}>
        <thead className={table.head}>
          <tr>
            <th className={table.th}>Run</th>
            <th className={table.th}>Started</th>
            <th className={table.th}>Accuracy</th>
            <th className={table.th}>Since the last run</th>
            <th className={`${table.th} text-right`}>Tokens per answer</th>
            <th className={`${table.th} text-right`}>Cost</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => (
            <tr key={run.id} className={table.row} aria-selected={selected === run.id}>
              <th scope="row" className={`${table.td} text-left font-normal`}>
                <button
                  type="button"
                  className="text-left font-medium text-accent hover:underline"
                  aria-pressed={selected === run.id}
                  onClick={() => onSelect(run.id)}
                >
                  {run.set_name}
                </button>
                <span className="mt-0.5 flex flex-wrap gap-1">
                  <Badge tone={run.kind === "agents" ? "accent" : "neutral"}>{run.kind}</Badge>
                  <Badge>{run.mode}</Badge>
                  {run.sampled && <Badge tone="warning">sample</Badge>}
                  {run.skipped > 0 && <Badge tone="warning">{run.skipped} skipped</Badge>}
                </span>
              </th>
              <td className={table.td}>{formatTime(run.started_at, locale)}</td>
              <td className={`${table.td} tabular-nums`}>{accuracy(run, locale)}</td>
              <td className={table.td}>
                <Changes run={run} />
              </td>
              <td className={table.num}>{formatCount(run.tokens_per_answer === null ? null : Math.round(run.tokens_per_answer), locale)}</td>
              <td className={table.num}>{money(run.cost, locale)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </ScrollRegion>
  );
}

function CasesTable({ cases, label }: { cases: CaseRow[]; label: string }) {
  const { ui } = useConfig();
  return (
    <ScrollRegion label={`${label} table`}>
      <table aria-label={label} className={table.table}>
        <thead className={table.head}>
          <tr>
            <th className={table.th}>Case</th>
            <th className={table.th}>Result</th>
            <th className={table.th}>Expected</th>
            <th className={table.th}>Got</th>
            <th className={`${table.th} text-right`}>Tokens</th>
            <th className={`${table.th} text-right`}>Latency</th>
          </tr>
        </thead>
        <tbody>
          {cases.map((c) => (
            <tr key={c.id} className={table.row}>
              <th scope="row" className={`${table.td} text-left font-normal`}>
                <span className="font-mono text-xs text-subtle">{c.id}</span>
                <span className="block text-fg">{c.question}</span>
                {c.reason && !c.correct && <span className="block text-xs text-danger">{c.reason}</span>}
              </th>
              <td className={table.td}>
                {c.skipped ? <Badge tone="warning">skipped</Badge> : c.correct ? <Badge tone="success">correct</Badge> : <Badge tone="danger">wrong</Badge>}
              </td>
              <td className={table.td}>{c.expected}</td>
              <td className={table.td}>
                {c.outcome ?? "—"}
                {c.lane && <span className="block text-xs text-muted">{c.lane}</span>}
              </td>
              <td className={table.num}>{formatCount(c.tokens, ui.defaultLocale)}</td>
              <td className={table.num}>{formatCount(c.latency_ms, ui.defaultLocale)} ms</td>
            </tr>
          ))}
        </tbody>
      </table>
    </ScrollRegion>
  );
}

function RunPanel({ id }: { id: string }) {
  const api = useApi();
  const { ui } = useConfig();
  const locale = ui.defaultLocale;
  const [filter, setFilter] = useState<CaseFilter>("wrong");
  const [search, setSearch] = useState("");
  const detail = useQuery({ queryKey: [...EVALS_KEY, id], queryFn: () => api.getJson<RunDetail>("evals", subPath("runs", id)) });
  const shown = useMemo(() => {
    const needle = search.trim().toLowerCase();
    return (detail.data?.cases ?? []).filter(
      (c) =>
        (filter === "all" || (!c.correct && !c.skipped)) &&
        (!needle || `${c.id} ${c.question} ${c.tags.join(" ")}`.toLowerCase().includes(needle)),
    );
  }, [detail.data, filter, search]);
  if (detail.isError) return <Alert>{errorText(detail.error)}</Alert>;
  if (!detail.data) return <Loading />;
  const { run, changes, skills, cases } = detail.data;
  const wrong = cases.filter((c) => !c.correct && !c.skipped).length;
  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <StatTile label="Accuracy" value={formatPercent(rate(run.correct, run.total), locale)} hint={`${run.correct} of ${run.total} cases`} />
        <StatTile
          label="Regressed"
          value={run.regressed}
          tone={run.regressed ? "danger" : undefined}
          hint={run.previous ? `since ${run.previous}` : "first run of this set and mode"}
        />
        <StatTile label="Fixed" value={run.fixed} tone={run.fixed ? "success" : undefined} />
        <StatTile
          label="Cost"
          value={money(run.cost, locale)}
          hint={run.tokens_per_answer === null ? undefined : `${formatCount(Math.round(run.tokens_per_answer), locale)} tokens per answer`}
        />
      </div>
      {run.previous && (
        <Card title="Since the last run" description={`Against ${run.previous}`} flush>
          {changes.length === 0 ? (
            <p className="p-4 text-sm text-muted">No case changed.</p>
          ) : (
            <ul aria-label="Changed cases" className="divide-y divide-border">
              {changes.map((c) => (
                <li key={c.id} className="flex items-start gap-3 px-4 py-2.5 text-sm">
                  <Badge tone={c.change === "regressed" ? "danger" : "success"}>{c.change}</Badge>
                  <span className="min-w-0">
                    <span className="font-mono text-xs text-subtle">{c.id}</span> <span className="text-fg">{c.question}</span>
                    {c.reason && (
                      <span className="block text-xs text-muted">
                        {c.change === "regressed" ? "Now: " : "Before: "}
                        {c.reason}
                      </span>
                    )}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Card>
      )}
      {skills.length > 0 && (
        <Card title="By skill version" description="Each skill version on the cases that called it" flush>
          <ScrollRegion label="Skill scores table">
            <table aria-label="Skill scores" className={table.table}>
              <thead className={table.head}>
                <tr>
                  <th className={table.th}>Skill</th>
                  <th className={table.th}>Stage</th>
                  <th className={table.th}>Correct</th>
                </tr>
              </thead>
              <tbody>
                {skills.map((s) => (
                  <tr key={`${s.skill}@${s.version}`} className={table.row}>
                    <th scope="row" className={`${table.td} text-left font-mono font-normal`}>
                      {s.skill}@{s.version}
                    </th>
                    <td className={table.td}>{s.purpose}</td>
                    <td className={`${table.td} tabular-nums`}>
                      {s.correct}/{s.cases} ({formatPercent(rate(s.correct, s.cases), locale)})
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollRegion>
        </Card>
      )}
      <Card title="Cases" description={`${wrong} not correct of ${cases.length}`} flush>
        <div className="p-3">
          <Toolbar label="Case filters">
            <Segmented<CaseFilter>
              label="Show"
              value={filter}
              options={[
                { value: "wrong", label: "Not correct", count: wrong },
                { value: "all", label: "All", count: cases.length },
              ]}
              onChange={setFilter}
            />
            <SearchInput label="Search cases" value={search} onChange={setSearch} placeholder="Id, question or tag" />
          </Toolbar>
        </div>
        {shown.length ? (
          <CasesTable cases={shown} label={`Cases of ${run.id}`} />
        ) : (
          <p className="px-4 pb-4 text-sm text-muted">{filter === "wrong" ? "Every case is correct." : "No case matches."}</p>
        )}
      </Card>
    </div>
  );
}

export function EvalsPage() {
  const api = useApi();
  const [kind, setKind] = useState<KindFilter>("all");
  const [picked, setPicked] = useState<string | null>(null);
  const runs = useQuery({ queryKey: EVALS_KEY, queryFn: () => api.getJson<RunListing[]>("evals", "runs") });
  const all = runs.data ?? [];
  const shown = all.filter((r) => kind === "all" || r.kind === kind);
  const selected = picked ?? shown[0]?.id ?? null;
  return (
    <div className="space-y-6">
      <PageHeader
        title="Evals"
        description="Golden-set and agent runs, newest first. Each is compared with the run before it of the same set and mode: a case right then and wrong now regressed."
      />
      {runs.isError && <Alert>{errorText(runs.error)}</Alert>}
      <Card title="Runs" flush>
        <div className="p-3">
          <Toolbar label="Run filters">
            <Segmented<KindFilter>
              label="Kind"
              value={kind}
              options={[
                { value: "all", label: "All", count: all.length },
                { value: "golden", label: "Golden set", count: all.filter((r) => r.kind === "golden").length },
                { value: "agents", label: "Agents", count: all.filter((r) => r.kind === "agents").length },
              ]}
              onChange={(value) => {
                setKind(value);
                setPicked(null);
              }}
            />
          </Toolbar>
        </div>
        {runs.isPending ? (
          <div className="p-4">
            <Loading />
          </div>
        ) : shown.length ? (
          <RunsTable runs={shown} selected={selected} onSelect={setPicked} />
        ) : (
          <EmptyState icon={FlaskConical} title="No eval runs yet">
            Runs appear here once <code>make eval-replay</code>, <code>make eval</code> or <code>make agent-eval-replay</code> writes a report.
          </EmptyState>
        )}
      </Card>
      {selected && (
        <section aria-label={`Run ${selected}`} className="space-y-3">
          <h2 className="text-lg font-semibold text-fg">{selected}</h2>
          <RunPanel key={selected} id={selected} />
        </section>
      )}
    </div>
  );
}
