import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Check, ShieldCheck, X } from "lucide-react";
import { useState, type FormEvent } from "react";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import { Alert, Badge, Button, Card, controlClass, EmptyState, errorText, Field, formatTime, KeyValues, LoadingRows, PageHeader, ScrollRegion, StatusBadge, subPath, table, type Tone } from "../../ui";
import { APPROVALS_KEY, who, type ApprovalView, type DecisionResult, type Verdict } from "./api";

const VERDICT_TONE: Record<Verdict["outcome"], Tone> = { approve: "success", review: "warning", reject: "danger" };
const VERDICT_LABEL: Record<Verdict["outcome"], string> = {
  approve: "Laya: approve",
  review: "Laya: needs a look",
  reject: "Laya: reject",
};

function VerdictBadge({ verdict }: { verdict: Verdict | null }) {
  if (!verdict) return <span className="text-xs text-muted">No verdict</span>;
  const label = verdict.reviewer === "laya" ? VERDICT_LABEL[verdict.outcome] : `${verdict.reviewer}: ${verdict.outcome}`;
  return <Badge tone={VERDICT_TONE[verdict.outcome]}>{label}</Badge>;
}

function Arguments({ value }: { value: Record<string, unknown> }) {
  return (
    <pre
      aria-label="Arguments"
      tabIndex={0}
      className="max-h-72 overflow-auto rounded-md bg-surface-muted p-3 font-mono text-xs text-fg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
    >
      {JSON.stringify(value, null, 2)}
    </pre>
  );
}

function Decide({ approval, onDone }: { approval: ApprovalView; onDone: (result: DecisionResult, verb: string) => void }) {
  const api = useApi();
  const [note, setNote] = useState("");
  const decide = useMutation({
    mutationFn: ({ verb, body }: { verb: "approve" | "reject" | "cancel"; body: Record<string, string> }) =>
      api.postJson<DecisionResult>("approvals", subPath(approval.approval_id, verb), body),
    onSuccess: (result, { verb }) => {
      setNote("");
      onDone(result, verb);
    },
  });
  const submit = (event: FormEvent) => event.preventDefault();
  const busy = decide.isPending;
  return (
    <form aria-label="Decision" onSubmit={submit} className="space-y-3">
      <Field label="Note or reason" hint="A note goes with an approval; a rejection needs a reason.">
        <textarea className={`${controlClass} h-auto min-h-20 py-1.5`} value={note} onChange={(e) => setNote(e.target.value)} />
      </Field>
      {decide.isError && <Alert>{errorText(decide.error)}</Alert>}
      <div className="flex flex-wrap gap-2">
        {approval.can_decide && (
          <>
            <Button variant="primary" disabled={busy} onClick={() => decide.mutate({ verb: "approve", body: { note } })}>
              <Check aria-hidden className="size-4" />
              Approve and run
            </Button>
            <Button
              variant="danger"
              disabled={busy || !note.trim()}
              onClick={() => decide.mutate({ verb: "reject", body: { reason: note } })}
            >
              <X aria-hidden className="size-4" />
              Reject
            </Button>
          </>
        )}
        {approval.can_cancel && (
          <Button disabled={busy} onClick={() => decide.mutate({ verb: "cancel", body: { reason: note } })}>
            Withdraw
          </Button>
        )}
      </div>
    </form>
  );
}

function Detail({ approval, onDone }: { approval: ApprovalView; onDone: (result: DecisionResult, verb: string) => void }) {
  const { ui } = useConfig();
  const { verdict } = approval;
  return (
    <Card title={approval.tool} description={`version ${approval.tool_version}`} label="Held call">
      <div className="space-y-4">
        <KeyValues
          items={[
            ["Status", <StatusBadge key="s" status={approval.status} />],
            ["Requested by", who(approval.requested_by)],
            ["On behalf of", approval.on_behalf_of ?? "—"],
            ["Requested", formatTime(approval.requested_at, ui.defaultLocale)],
            ["Expires", formatTime(approval.expires_at, ui.defaultLocale)],
          ]}
        />
        <div className="space-y-1.5">
          <h3 className="text-sm font-medium text-fg">Arguments</h3>
          <Arguments value={approval.arguments} />
        </div>
        <section aria-label="Verdict" className="space-y-1.5">
          <h3 className="flex items-center gap-2 text-sm font-medium text-fg">
            Verdict <VerdictBadge verdict={verdict} />
          </h3>
          {verdict && (
            <div className="space-y-1 text-sm text-muted">
              {verdict.summary && <p>{verdict.summary}</p>}
              {verdict.reasons.length > 0 && (
                <ul className="list-disc pl-5">
                  {verdict.reasons.map((reason) => (
                    <li key={reason}>{reason}</li>
                  ))}
                </ul>
              )}
              {verdict.rules.length > 0 && (
                <p className="text-xs">
                  Rules {verdict.rules.join(", ")}
                  {verdict.version && ` · ${verdict.version}`}
                </p>
              )}
            </div>
          )}
          <p className="text-xs text-muted">A verdict is advice; the decision is yours.</p>
        </section>
        {(approval.can_decide || approval.can_cancel) && <Decide approval={approval} onDone={onDone} />}
      </div>
    </Card>
  );
}

const PAST: Record<string, string> = { approve: "Approved", reject: "Rejected", cancel: "Withdrawn" };

/** Held tool calls waiting for a person: an approver sees those they may decide (never their own). */
export function ApprovalsPage() {
  const api = useApi();
  const { ui } = useConfig();
  const client = useQueryClient();
  const [selected, setSelected] = useState<string | null>(null);
  const [message, setMessage] = useState<{ tone: "success" | "danger"; text: string } | null>(null);
  const inbox = useQuery({
    queryKey: APPROVALS_KEY,
    queryFn: () => api.getJson<ApprovalView[]>("approvals"),
    refetchInterval: ui.pollIntervalMs,
  });
  const items = inbox.data ?? [];
  const current = items.find((a) => a.approval_id === selected) ?? null;

  const done = (result: DecisionResult, verb: string) => {
    const { approval } = result;
    const failed = approval.status === "failed";
    const ran = verb === "approve" ? (failed ? ` It didn't complete: ${result.message}` : " It ran.") : "";
    setMessage({ tone: failed ? "danger" : "success", text: `${PAST[verb] ?? "Done"}: ${approval.tool}.${ran}` });
    setSelected(null);
    void client.invalidateQueries({ queryKey: APPROVALS_KEY });
  };

  return (
    <section className="space-y-6">
      <PageHeader
        title="Approvals"
        description="Tool calls with side effects wait here until a person approves them. You never see calls you or your agents made."
      />
      {message && (
        <Alert tone={message.tone} role="status">
          {message.text}
        </Alert>
      )}
      {inbox.isError && <Alert>{errorText(inbox.error)}</Alert>}
      {!inbox.isPending && items.length === 0 ? (
        <Card>
          <EmptyState icon={ShieldCheck} title="Nothing waiting for you">
            Held calls you may decide appear here as agents make them.
          </EmptyState>
        </Card>
      ) : (
        <div className="grid gap-6 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
          <Card flush label="Waiting">
            <ScrollRegion label="Waiting calls">
              <table aria-label="Waiting" aria-busy={inbox.isPending} className={table.table}>
                <thead className={table.head}>
                  <tr>
                    <th className={table.th}>Tool</th>
                    <th className={table.th}>Requested by</th>
                    <th className={table.th}>Requested</th>
                    <th className={table.th}>Expires</th>
                    <th className={table.th}>Verdict</th>
                  </tr>
                </thead>
                <tbody>
                  {inbox.isPending ? (
                    <LoadingRows columns={5} />
                  ) : (
                    items.map((a) => (
                      <tr key={a.approval_id} className={`${table.row} ${a.approval_id === selected ? "bg-accent-soft/60" : ""}`}>
                        <th scope="row" className={`${table.td} text-left font-normal`}>
                          <button
                            type="button"
                            className="font-mono text-xs text-accent hover:underline"
                            aria-pressed={a.approval_id === selected}
                            onClick={() => setSelected(a.approval_id)}
                          >
                            {a.tool}
                          </button>
                        </th>
                        <td className={table.td}>
                          {who(a.requested_by)}
                          {a.on_behalf_of && <span className="block text-xs text-muted">for {a.on_behalf_of}</span>}
                        </td>
                        <td className={table.td}>{formatTime(a.requested_at, ui.defaultLocale)}</td>
                        <td className={table.td}>{formatTime(a.expires_at, ui.defaultLocale)}</td>
                        <td className={table.td}>
                          <VerdictBadge verdict={a.verdict} />
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </ScrollRegion>
          </Card>
          {current ? (
            <Detail approval={current} onDone={done} />
          ) : (
            <Card>
              <p className="text-sm text-muted">Choose a call to see its arguments and decide.</p>
            </Card>
          )}
        </div>
      )}
    </section>
  );
}
