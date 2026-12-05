import { useQuery } from "@tanstack/react-query";
import { Lightbulb } from "lucide-react";
import { useState } from "react";

import { useApi } from "../../api";
import { useAuth } from "../../auth";
import { useConfig } from "../../config";
import { Alert, Card, controlClass, EmptyState, errorText, Field, formatPercent, formatTime, LoadingRows, PageHeader, Pagination, ScrollRegion, Segmented, Select, table, Tabs, Toolbar } from "../../ui";
import { FINDINGS_KEY, KIND_LABEL, money, SENDERS, THRESHOLDS_KEY, type FindingPage, type ThresholdsView } from "./api";
import { DigestPanel } from "./DigestPanel";
import { CheckBadge, FindingPanel, VerdictBadge } from "./FindingPanel";
import { ThresholdsPanel } from "./ThresholdsPanel";

type Tab = "inbox" | "digest" | "thresholds";
type CategoryFilter = "all" | "mistake" | "growth";

function Inbox({ domains }: { domains: string[] }) {
  const api = useApi();
  const { ui } = useConfig();
  const [category, setCategory] = useState<CategoryFilter>("all");
  const [kind, setKind] = useState("");
  const [verdict, setVerdict] = useState("");
  const [status, setStatus] = useState("open");
  const [domain, setDomain] = useState("");
  const [minImpact, setMinImpact] = useState("");
  const [page, setPage] = useState(0);
  const [selected, setSelected] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const params = new URLSearchParams();
  if (category !== "all") params.set("category", category);
  if (kind) params.set("kind", kind);
  if (verdict) params.set("verdict", verdict);
  if (domain) params.set("domain", domain);
  if (minImpact) params.set("min_impact", minImpact);
  for (const s of status === "open" ? ["new", "accepted"] : status ? [status] : []) params.append("status", s);
  params.set("limit", String(ui.pageSize));
  params.set("offset", String(page * ui.pageSize));
  const query = params.toString();
  const findings = useQuery({
    queryKey: [...FINDINGS_KEY, "list", query],
    queryFn: () => api.getJson<FindingPage>("insights", `findings?${query}`),
    refetchInterval: ui.pollIntervalMs,
  });
  const items = findings.data?.items ?? [];
  const pages = Math.max(1, Math.ceil((findings.data?.total ?? 0) / ui.pageSize));
  const filter = <T,>(set: (value: T) => void) => (value: T) => {
    set(value);
    setPage(0);
  };

  return (
    <div className="space-y-4">
      <Toolbar>
        <Segmented<CategoryFilter>
          label="Type"
          value={category}
          onChange={filter(setCategory)}
          options={[
            { value: "all", label: "All" },
            { value: "mistake", label: "Mistakes" },
            { value: "growth", label: "Growth" },
          ]}
        />
        <Select
          label="Finding"
          value={kind}
          onChange={filter(setKind)}
          options={[{ value: "", label: "Any" }, ...Object.entries(KIND_LABEL).map(([value, label]) => ({ value, label }))]}
        />
        <Select
          label="Verdict"
          value={verdict}
          onChange={filter(setVerdict)}
          options={[
            { value: "", label: "Any" },
            { value: "approve", label: "Approve" },
            { value: "hold", label: "Hold" },
            { value: "reject", label: "Reject" },
            { value: "none", label: "No verdict yet" },
          ]}
        />
        <Select
          label="Status"
          value={status}
          onChange={filter(setStatus)}
          options={[
            { value: "open", label: "Open" },
            { value: "new", label: "New" },
            { value: "accepted", label: "Accepted" },
            { value: "dismissed", label: "Dismissed" },
            { value: "", label: "All" },
          ]}
        />
        <Select
          label="Domain"
          value={domain}
          onChange={filter(setDomain)}
          options={[{ value: "", label: "All" }, ...domains.map((d) => ({ value: d, label: d }))]}
        />
        <Field label="Impact at least">
          <input
            type="number"
            min={0}
            className={`${controlClass} w-32`}
            value={minImpact}
            onChange={(e) => filter(setMinImpact)(e.target.value)}
          />
        </Field>
      </Toolbar>
      {message && (
        <Alert tone="success" role="status">
          {message}
        </Alert>
      )}
      {findings.isError && <Alert>{errorText(findings.error)}</Alert>}
      {!findings.isPending && items.length === 0 ? (
        <Card>
          <EmptyState icon={Lightbulb} title="No findings here">
            The nightly sweep files mistakes and growth opportunities here; change the filters to see others.
          </EmptyState>
        </Card>
      ) : (
        <div className="grid gap-6 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
          <Card flush label="Findings">
            <ScrollRegion label="Findings list">
              <table aria-label="Findings" aria-busy={findings.isPending} className={table.table}>
                <thead className={table.head}>
                  <tr>
                    <th className={table.th}>Finding</th>
                    <th className={table.th}>Impact</th>
                    <th className={table.th}>Confidence</th>
                    <th className={table.th}>Verdict</th>
                    <th className={table.th}>Evidence</th>
                    <th className={table.th}>Found</th>
                  </tr>
                </thead>
                <tbody>
                  {findings.isPending ? (
                    <LoadingRows columns={6} />
                  ) : (
                    items.map((f) => (
                      <tr key={f.id} className={`${table.row} ${f.id === selected ? "bg-accent-soft/60" : ""}`}>
                        <th scope="row" className={`${table.td} text-left font-normal`}>
                          <button
                            type="button"
                            className="text-left text-accent hover:underline"
                            aria-pressed={f.id === selected}
                            onClick={() => {
                              setSelected(f.id);
                              setMessage(null);
                            }}
                          >
                            {f.title}
                          </button>
                          <span className="block text-xs text-muted">
                            {KIND_LABEL[f.kind]} · {f.domain} · {f.status}
                          </span>
                        </th>
                        <td className={`${table.td} tabular-nums`}>
                          {f.impact ? money(f.impact.amount, f.impact.currency, ui.defaultLocale) : "—"}
                        </td>
                        <td className={`${table.td} tabular-nums`}>{formatPercent(f.confidence, ui.defaultLocale)}</td>
                        <td className={table.td}>
                          <VerdictBadge verdict={f.verdict} />
                        </td>
                        <td className={table.td}>
                          <CheckBadge status={f.validation} />
                        </td>
                        <td className={table.td}>{formatTime(f.detected_at, ui.defaultLocale)}</td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </ScrollRegion>
            {pages > 1 && (
              <div className="p-3">
                <Pagination page={page} pages={pages} summary={`${findings.data?.total ?? 0} findings`} onPage={setPage} />
              </div>
            )}
          </Card>
          {selected ? (
            <FindingPanel id={selected} onMessage={setMessage} />
          ) : (
            <Card>
              <p className="text-sm text-muted">Choose a finding to see its evidence, Laya's verdict and what to do.</p>
            </Card>
          )}
        </div>
      )}
    </div>
  );
}

/** Insights (P7.11): the findings inbox, the digest to send, and Laya's thresholds. */
export function InsightsPage() {
  const api = useApi();
  const auth = useAuth();
  const [tab, setTab] = useState<Tab>("inbox");
  const thresholds = useQuery({
    queryKey: THRESHOLDS_KEY,
    queryFn: () => api.getJson<ThresholdsView>("insights", "thresholds"),
  });
  const domains = thresholds.data?.domains.map((d) => d.domain) ?? [];
  const sender = auth.hasAnyRole(SENDERS);
  const tabs: { value: Tab; label: string }[] = [
    { value: "inbox", label: "Inbox" },
    ...(sender ? [{ value: "digest" as Tab, label: "Digest" }] : []),
    { value: "thresholds", label: "Laya's thresholds" },
  ];
  return (
    <section className="space-y-6">
      <PageHeader
        title="Insights"
        description="Mistakes and growth opportunities the nightly sweep found, each re-checked and judged by Laya. Nothing leaves without an approver."
      />
      <Tabs<Tab> label="Insights" value={tab} tabs={tabs} onChange={setTab} />
      {tab === "inbox" && <Inbox domains={domains} />}
      {tab === "digest" && sender && <DigestPanel domains={domains} />}
      {tab === "thresholds" && <ThresholdsPanel view={thresholds} />}
    </section>
  );
}
