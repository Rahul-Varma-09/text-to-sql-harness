import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, MessageSquareText, RefreshCw, Ticket, X } from "lucide-react";
import { useState, type FormEvent } from "react";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import { Alert, Badge, Button, Card, controlClass, errorText, Field, formatPercent, formatTime, KeyValues, Loading, Select, subPath, type Tone } from "../../ui";
import { FINDINGS_KEY, KIND_LABEL, money, type CallView, type CheckStatus, type Decision, type Evidence, type FindingDetail, type Narration } from "./api";

export const VERDICT_TONE: Record<Decision, Tone> = { approve: "success", hold: "warning", reject: "danger" };
const VERDICT_LABEL: Record<Decision, string> = { approve: "Laya: approve", hold: "Laya: hold", reject: "Laya: reject" };
const CHECK_TONE: Record<CheckStatus, Tone> = { verified: "success", mismatch: "danger", unverifiable: "warning", failed: "warning" };

export function VerdictBadge({ verdict }: { verdict: Decision | null }) {
  if (!verdict) return <span className="text-xs text-muted">No verdict yet</span>;
  return <Badge tone={VERDICT_TONE[verdict]}>{VERDICT_LABEL[verdict]}</Badge>;
}

export function CheckBadge({ status }: { status: CheckStatus | null }) {
  if (!status) return <span className="text-xs text-muted">Not re-checked</span>;
  return <Badge tone={CHECK_TONE[status]}>{status === "verified" ? "Evidence verified" : `Evidence ${status}`}</Badge>;
}

function number(value: number | null, locale: string): string {
  if (value === null) return "—";
  return new Intl.NumberFormat(locale, { maximumFractionDigits: 2 }).format(value);
}

function period(evidence: Evidence): string {
  const time = evidence.ir.time;
  if (!time) return "—";
  const p = time.period as { kind: string; start?: string; end?: string; unit?: string; count?: number };
  return p.kind === "absolute" ? `${p.start} to ${p.end}` : `last ${p.count} ${p.unit}(s)`;
}

function EvidenceList({ finding }: { finding: FindingDetail }) {
  const { ui } = useConfig();
  return (
    <section aria-label="Evidence" className="space-y-2">
      <h3 className="flex items-center gap-2 text-sm font-medium text-fg">
        Evidence <CheckBadge status={finding.validation} />
      </h3>
      {finding.evidence.map((e, i) => {
        const check = finding.validation_detail?.checks.find((c) => c.index === i);
        return (
          <KeyValues
            key={e.result_hash}
            items={[
              ["Measured", `${e.measure?.kind ?? "value"} of ${e.measure?.metric ?? e.ir.metrics.join(", ")}`],
              ["Period", period(e)],
              ["Observed", number(e.observed, ui.defaultLocale)],
              ["Expected", number(e.expected, ui.defaultLocale)],
              ["Records", number(e.sample_size, ui.defaultLocale)],
              ["Re-run gave", check ? `${number(check.recomputed, ui.defaultLocale)}${check.message ? ` (${check.message})` : ""}` : "—"],
            ]}
          />
        );
      })}
    </section>
  );
}

function VerdictSection({ finding }: { finding: FindingDetail }) {
  const verdict = finding.verdict_detail;
  return (
    <section aria-label="Verdict" className="space-y-1.5">
      <h3 className="flex items-center gap-2 text-sm font-medium text-fg">
        Verdict <VerdictBadge verdict={finding.verdict} />
      </h3>
      {verdict && (
        <div className="space-y-1 text-sm text-muted">
          <ul className="list-disc pl-5">
            {verdict.reasons.map((reason) => (
              <li key={reason}>{reason}</li>
            ))}
          </ul>
          <p className="text-xs">
            Rules {verdict.rule_ids.join(", ")} · {verdict.version}
          </p>
        </div>
      )}
    </section>
  );
}

function Explain({ id }: { id: string }) {
  const api = useApi();
  const [wanted, setWanted] = useState(false);
  const narration = useQuery({
    queryKey: [...FINDINGS_KEY, id, "narration"],
    queryFn: () => api.getJson<Narration>("insights", subPath("findings", id, "narration")),
    enabled: wanted,
    staleTime: Infinity,
  });
  if (!wanted) {
    return (
      <Button onClick={() => setWanted(true)}>
        <MessageSquareText aria-hidden className="size-4" />
        Explain in words
      </Button>
    );
  }
  return (
    <section aria-label="In words" className="space-y-2 rounded-md bg-surface-muted p-3 text-sm">
      {narration.isPending && <Loading>Writing it up…</Loading>}
      {narration.isError && <Alert>{errorText(narration.error)}</Alert>}
      {narration.data && (
        <>
          <p className="font-medium text-fg">{narration.data.headline}</p>
          <p>{narration.data.what_happened}</p>
          <p>
            <span className="font-medium">Why it matters: </span>
            {narration.data.why_it_matters}
          </p>
          <p>
            <span className="font-medium">Next step: </span>
            {narration.data.next_step}
          </p>
        </>
      )}
    </section>
  );
}

function Decide({ finding, onMessage }: { finding: FindingDetail; onMessage: (text: string) => void }) {
  const api = useApi();
  const client = useQueryClient();
  const [note, setNote] = useState("");
  const act = useMutation({
    mutationFn: (verb: "accept" | "dismiss" | "recheck") =>
      api.postJson<FindingDetail>("insights", subPath("findings", finding.id, verb), verb === "recheck" ? {} : { note }),
    onSuccess: (updated, verb) => {
      setNote("");
      client.setQueryData([...FINDINGS_KEY, finding.id], updated);
      void client.invalidateQueries({ queryKey: FINDINGS_KEY });
      const done = { accept: "Accepted", dismiss: "Dismissed", recheck: "Re-checked" }[verb];
      onMessage(`${done}: ${updated.title}.`);
    },
  });
  const busy = act.isPending;
  return (
    <form aria-label="Decision" onSubmit={(e: FormEvent) => e.preventDefault()} className="space-y-3">
      <Field label="Note" hint="Why you accept or dismiss it: it is kept beside Laya's verdict.">
        <textarea className={`${controlClass} h-auto min-h-16 py-1.5`} value={note} onChange={(e) => setNote(e.target.value)} />
      </Field>
      {act.isError && <Alert>{errorText(act.error)}</Alert>}
      <div className="flex flex-wrap gap-2">
        <Button variant="primary" disabled={busy} onClick={() => act.mutate("accept")}>
          <Check aria-hidden className="size-4" />
          Accept
        </Button>
        <Button disabled={busy} onClick={() => act.mutate("dismiss")}>
          <X aria-hidden className="size-4" />
          Dismiss
        </Button>
        <Button disabled={busy} onClick={() => act.mutate("recheck")}>
          <RefreshCw aria-hidden className="size-4" />
          Re-check evidence
        </Button>
      </div>
    </form>
  );
}

function RequestTicket({ finding, onMessage }: { finding: FindingDetail; onMessage: (text: string) => void }) {
  const api = useApi();
  const [priority, setPriority] = useState("normal");
  const [assignee, setAssignee] = useState("");
  const ask = useMutation({
    mutationFn: () =>
      api.postJson<CallView>("insights", subPath("findings", finding.id, "ticket"), {
        priority,
        assignee: assignee.trim() || null,
      }),
    onSuccess: (call) =>
      onMessage(
        call.decision === "held"
          ? "Ticket requested: it waits in Approvals until an approver approves it."
          : `Ticket not requested: ${call.message}`,
      ),
  });
  return (
    <form aria-label="Ticket" onSubmit={(e: FormEvent) => e.preventDefault()} className="flex flex-wrap items-end gap-2">
      <Select
        label="Priority"
        value={priority}
        onChange={setPriority}
        options={[
          { value: "low", label: "Low" },
          { value: "normal", label: "Normal" },
          { value: "high", label: "High" },
        ]}
      />
      <Field label="Assignee">
        <input className={controlClass} value={assignee} onChange={(e) => setAssignee(e.target.value)} />
      </Field>
      <Button disabled={ask.isPending} onClick={() => ask.mutate()}>
        <Ticket aria-hidden className="size-4" />
        Request a ticket
      </Button>
      {ask.isError && <Alert>{errorText(ask.error)}</Alert>}
    </form>
  );
}

/** One finding in full: what was found, the evidence and its re-check, Laya's verdict, words. */
export function FindingPanel({ id, onMessage }: { id: string; onMessage: (text: string) => void }) {
  const api = useApi();
  const { ui } = useConfig();
  const detail = useQuery({
    queryKey: [...FINDINGS_KEY, id],
    queryFn: () => api.getJson<FindingDetail>("insights", subPath("findings", id)),
  });
  if (detail.isPending) return <Card><Loading /></Card>;
  if (detail.isError) return <Card><Alert>{errorText(detail.error)}</Alert></Card>;
  const f = detail.data;
  const segment = Object.entries(f.segment).map(([k, v]) => `${k.split(".").pop()} ${String(v)}`);
  return (
    <Card title={f.title} description={f.summary} label="Finding">
      <div className="space-y-5">
        <KeyValues
          items={[
            ["Type", `${KIND_LABEL[f.kind]} (${f.category})`],
            ["Domain", f.domain],
            ["Segment", segment.join(", ") || "Overall"],
            ["Estimated impact", f.impact ? `${money(f.impact.amount, f.impact.currency, ui.defaultLocale)}: ${f.impact.basis}` : "No money estimate"],
            ["Confidence", formatPercent(f.confidence, ui.defaultLocale)],
            ["Status", f.disposition ? `${f.status} by ${f.disposition.by}${f.disposition.note ? `: ${f.disposition.note}` : ""}` : f.status],
            ["Seen", `${f.times_seen} time(s), last ${formatTime(f.detected_at, ui.defaultLocale)}`],
            ["Detector", `${f.detector} · ${f.detector_version}`],
          ]}
        />
        <EvidenceList finding={f} />
        <VerdictSection finding={f} />
        <Explain id={f.id} />
        {f.can_decide && <Decide finding={f} onMessage={onMessage} />}
        {f.can_send && <RequestTicket finding={f} onMessage={onMessage} />}
      </div>
    </Card>
  );
}
