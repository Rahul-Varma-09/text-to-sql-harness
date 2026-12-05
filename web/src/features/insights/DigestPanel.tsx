import { useMutation, useQuery } from "@tanstack/react-query";
import { Mail } from "lucide-react";
import { useState, type FormEvent } from "react";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import { Alert, Button, Card, controlClass, EmptyState, errorText, Field, Loading, Select } from "../../ui";
import { money, type CallView, type DigestView } from "./api";
import { VerdictBadge } from "./FindingPanel";

/** The digest that would go out now, and asking for it to be sent (an approver decides). */
export function DigestPanel({ domains }: { domains: string[] }) {
  const api = useApi();
  const { ui } = useConfig();
  const [domain, setDomain] = useState("");
  const [left, setLeft] = useState<Set<string>>(new Set());
  const [recipients, setRecipients] = useState("");
  const [note, setNote] = useState("");
  const [message, setMessage] = useState<string | null>(null);
  const query = domain ? `?domain=${encodeURIComponent(domain)}` : "";
  const preview = useQuery({
    queryKey: ["insights", "digest", domain],
    queryFn: () => api.getJson<DigestView>("insights", `digest${query}`),
  });
  const items = preview.data?.items ?? [];
  const chosen = items.filter((i) => !left.has(i.finding_id));
  const send = useMutation({
    mutationFn: () =>
      api.postJson<CallView>("insights", "digest/send", {
        finding_ids: chosen.map((i) => i.finding_id),
        recipients: recipients.split(/[,\s]+/).filter(Boolean),
        domain: domain || null,
        note,
      }),
    onSuccess: (call) =>
      setMessage(
        call.decision === "held"
          ? `Digest of ${chosen.length} finding(s) waits in Approvals until an approver approves it.`
          : `Not sent: ${call.message}`,
      ),
  });
  const toggle = (id: string) =>
    setLeft((was) => {
      const next = new Set(was);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <div className="space-y-4">
      <Select
        label="Domain"
        value={domain}
        onChange={(value) => {
          setDomain(value);
          setLeft(new Set());
        }}
        options={[{ value: "", label: "All domains" }, ...domains.map((d) => ({ value: d, label: d }))]}
        className="max-w-xs"
      />
      {message && (
        <Alert tone="success" role="status">
          {message}
        </Alert>
      )}
      {preview.isPending && <Loading>Writing the digest…</Loading>}
      {preview.isError && <Alert>{errorText(preview.error)}</Alert>}
      {preview.data && items.length === 0 && (
        <Card>
          <EmptyState icon={Mail} title="Nothing to send">
            No open findings for this digest.
          </EmptyState>
        </Card>
      )}
      {preview.data && items.length > 0 && (
        <Card
          title={preview.data.title}
          description={`${chosen.length} of ${items.length} finding(s), ${money(
            chosen.reduce((sum, i) => sum + (i.impact ?? 0), 0),
            preview.data.currency,
            ui.defaultLocale,
          )} estimated at stake`}
          label="Digest preview"
        >
          <ol className="space-y-4">
            {items.map((item) => (
              <li key={item.finding_id} className="space-y-1 text-sm">
                <label className="flex items-start gap-2 font-medium text-fg">
                  <input
                    type="checkbox"
                    className="mt-1"
                    checked={!left.has(item.finding_id)}
                    onChange={() => toggle(item.finding_id)}
                  />
                  <span>{item.narration.headline}</span>
                </label>
                <p className="pl-6 text-muted">{item.narration.what_happened}</p>
                <p className="pl-6 text-muted">
                  <span className="font-medium">Next step: </span>
                  {item.narration.next_step}
                </p>
                <div className="flex gap-2 pl-6">
                  <VerdictBadge verdict={item.verdict} />
                  {item.impact !== null && <span className="text-xs text-muted">{money(item.impact, preview.data.currency, ui.defaultLocale)}</span>}
                </div>
              </li>
            ))}
          </ol>
          <form aria-label="Send digest" onSubmit={(e: FormEvent) => e.preventDefault()} className="mt-6 space-y-3 border-t border-border pt-4">
            <Field label="Recipients" hint="Email addresses, separated by commas.">
              <input className={controlClass} value={recipients} onChange={(e) => setRecipients(e.target.value)} />
            </Field>
            <Field label="Note" hint="Opens the message; the approver sees it too.">
              <textarea className={`${controlClass} h-auto min-h-16 py-1.5`} value={note} onChange={(e) => setNote(e.target.value)} />
            </Field>
            {send.isError && <Alert>{errorText(send.error)}</Alert>}
            <Button
              variant="primary"
              disabled={send.isPending || chosen.length === 0 || !recipients.trim()}
              onClick={() => send.mutate()}
            >
              <Mail aria-hidden className="size-4" />
              Send for approval
            </Button>
          </form>
        </Card>
      )}
    </div>
  );
}
