import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { OctagonX, ScrollText } from "lucide-react";
import { useState, type FormEvent } from "react";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import { Alert, Badge, Button, Card, controlClass, EmptyState, errorText, Field, formatTime, KeyValues, Loading, LoadingRows, ScrollRegion, subPath, table, Toolbar, type Tone } from "../../ui";
import { who } from "../approvals/api";
import { AUDIT_KEY, describeLimit, POLICY_KEY, TOKENS_KEY, type AuditEntry, type PolicyView, type TokenState, type TokensView } from "./api";

const STATE_TONE: Record<TokenState, Tone> = { active: "success", expired: "neutral", revoked: "danger", killed: "danger" };
const list = (values: readonly string[] | null) => (values && values.length > 0 ? values.join(", ") : "any");

// ------------------------------------------------------------------ tokens and the kill switch

function KillSwitchCard({ data }: { data: TokensView }) {
  const api = useApi();
  const { ui } = useConfig();
  const client = useQueryClient();
  const [reason, setReason] = useState("");
  const [confirming, setConfirming] = useState(false);
  const engage = useMutation({
    mutationFn: () => api.postJson("admin", "kill-switch", { reason }),
    onSuccess: () => {
      setReason("");
      setConfirming(false);
      void client.invalidateQueries({ queryKey: TOKENS_KEY });
    },
  });
  const switchState = data.kill_switch;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (confirming) engage.mutate();
    else setConfirming(true);
  };
  return (
    <Card
      title="Kill switch"
      description="Refuses every tool token issued until now, everywhere. Agents need new tokens to run again."
    >
      <div className="space-y-3">
        <p className="text-sm text-fg">
          {switchState.engaged && switchState.cutoff
            ? `Engaged: tokens issued up to ${formatTime(switchState.cutoff, ui.defaultLocale)} are refused.`
            : "Not engaged."}
        </p>
        <form aria-label="Engage the kill switch" onSubmit={submit} className="flex flex-wrap items-end gap-2">
          <Field label="Reason">
            <input className={controlClass} value={reason} onChange={(e) => setReason(e.target.value)} />
          </Field>
          <Button type="submit" variant="danger" disabled={!reason.trim() || engage.isPending}>
            <OctagonX aria-hidden className="size-4" />
            {confirming ? "Confirm: stop every token" : "Engage"}
          </Button>
          {confirming && (
            <Button onClick={() => setConfirming(false)} disabled={engage.isPending}>
              Cancel
            </Button>
          )}
        </form>
        {engage.isError && <Alert>{errorText(engage.error)}</Alert>}
      </div>
    </Card>
  );
}

export function TokensPanel() {
  const api = useApi();
  const { ui } = useConfig();
  const client = useQueryClient();
  const tokens = useQuery({ queryKey: TOKENS_KEY, queryFn: () => api.getJson<TokensView>("admin", "tokens") });
  const revoke = useMutation({
    mutationFn: (tokenId: string) =>
      api.postJson("admin", subPath("tokens", tokenId, "revoke"), { reason: "revoked by an admin" }),
    onSuccess: () => void client.invalidateQueries({ queryKey: TOKENS_KEY }),
  });
  if (tokens.isError) return <Alert>{errorText(tokens.error)}</Alert>;
  if (!tokens.data) return <Loading />;
  const rows = tokens.data.tokens;
  return (
    <div className="space-y-6">
      <KillSwitchCard data={tokens.data} />
      {revoke.isError && <Alert>{errorText(revoke.error)}</Alert>}
      <Card flush label="Tool tokens" title="Tool tokens" description="The newest issued; revoking one revokes everything delegated from it.">
        {rows.length === 0 ? (
          <EmptyState title="No tool tokens issued yet" />
        ) : (
          <ScrollRegion label="Tool tokens table">
            <table aria-label="Tool tokens" className={table.table}>
              <thead className={table.head}>
                <tr>
                  <th className={table.th}>Holder</th>
                  <th className={table.th}>Tools</th>
                  <th className={`${table.th} text-right`}>Budget</th>
                  <th className={table.th}>Issued</th>
                  <th className={table.th}>Expires</th>
                  <th className={table.th}>State</th>
                  <th className={table.th}>
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {rows.map((t) => (
                  <tr key={t.token_id} className={table.row}>
                    <th scope="row" className={`${table.td} text-left font-normal`}>
                      {who(t.principal)}
                      {t.depth > 0 && <span className="block text-xs text-muted">delegated {t.depth}×</span>}
                    </th>
                    <td className={`${table.td} font-mono text-xs`}>{t.scopes.join(", ")}</td>
                    <td className={table.num}>{t.budget_units}</td>
                    <td className={table.td}>
                      {formatTime(t.issued_at, ui.defaultLocale)}
                      <span className="block text-xs text-muted">by {who(t.issued_by)}</span>
                    </td>
                    <td className={table.td}>{formatTime(t.expires_at, ui.defaultLocale)}</td>
                    <td className={table.td}>
                      <Badge tone={STATE_TONE[t.state]} dot>
                        {t.state}
                      </Badge>
                    </td>
                    <td className={table.td}>
                      {t.state === "active" && (
                        <Button
                          size="sm"
                          variant="danger"
                          disabled={revoke.isPending}
                          aria-label={`Revoke ${who(t.principal)}'s token ${t.token_id.slice(0, 8)}`}
                          onClick={() => revoke.mutate(t.token_id)}
                        >
                          Revoke
                        </Button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </ScrollRegion>
        )}
      </Card>
    </div>
  );
}

// ------------------------------------------------------------------ policy

export function PolicyPanel() {
  const api = useApi();
  const policy = useQuery({ queryKey: POLICY_KEY, queryFn: () => api.getJson<PolicyView>("admin", "policy") });
  if (policy.isError) return <Alert>{errorText(policy.error)}</Alert>;
  if (!policy.data) return <Loading />;
  const { version, file, document } = policy.data;
  return (
    <div className="space-y-6">
      <Card title="Tool policy" description="Read-only here: the policy is a file, changed through review and a restart.">
        <KeyValues
          items={[
            ["Version", <span key="v" className="font-mono text-xs">{version}</span>],
            ["File", <span key="f" className="font-mono text-xs">{file}</span>],
            ["When no rule matches", policy.data.default === "deny" ? "Deny" : "Allow"],
          ]}
        />
      </Card>
      <Card flush title="Rules" description="A call runs when an allow rule matches and no deny rule does.">
        <ScrollRegion label="Rules table">
          <table aria-label="Rules" className={table.table}>
            <thead className={table.head}>
              <tr>
                <th className={table.th}>Rule</th>
                <th className={table.th}>Effect</th>
                <th className={table.th}>Tools</th>
                <th className={table.th}>Who</th>
                <th className={table.th}>Arguments</th>
              </tr>
            </thead>
            <tbody>
              {document.rules.map((rule) => (
                <tr key={rule.id} className={table.row}>
                  <th scope="row" className={`${table.td} text-left font-mono text-xs font-normal`}>
                    {rule.id}
                    {rule.reason && <span className="block font-sans text-muted">{rule.reason}</span>}
                  </th>
                  <td className={table.td}>
                    <Badge tone={rule.effect === "allow" ? "success" : "danger"}>{rule.effect}</Badge>
                  </td>
                  <td className={`${table.td} font-mono text-xs`}>{rule.tools.join(", ")}</td>
                  <td className={table.td}>
                    roles: {list(rule.roles)}
                    <span className="block text-xs text-muted">kinds: {list(rule.kinds)}</span>
                  </td>
                  <td className={table.td}>
                    {Object.entries(rule.arguments).map(([name, limit]) => (
                      <span key={name} className="block text-xs">
                        <code>{name}</code> {describeLimit(limit)}
                      </span>
                    ))}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </ScrollRegion>
      </Card>
      <Card flush title="Who sees sensitive fields" description="Sensitive output stays masked unless a rule clears the caller.">
        <ScrollRegion label="Clear rules table">
          <table aria-label="Clear rules" className={table.table}>
            <thead className={table.head}>
              <tr>
                <th className={table.th}>Rule</th>
                <th className={table.th}>Fields</th>
                <th className={table.th}>Who</th>
              </tr>
            </thead>
            <tbody>
              {document.clear.map((rule) => (
                <tr key={rule.id} className={table.row}>
                  <th scope="row" className={`${table.td} text-left font-mono text-xs font-normal`}>
                    {rule.id}
                  </th>
                  <td className={`${table.td} font-mono text-xs`}>
                    {rule.tools.join(", ")}: {rule.fields.join(", ")}
                  </td>
                  <td className={table.td}>
                    roles: {list(rule.roles)}
                    <span className="block text-xs text-muted">kinds: {list(rule.kinds)}</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </ScrollRegion>
      </Card>
    </div>
  );
}

// ------------------------------------------------------------------ audit

export function AuditPanel() {
  const api = useApi();
  const { ui } = useConfig();
  const [draft, setDraft] = useState({ action: "", subject: "" });
  const [search, setSearch] = useState({ action: "", subject: "" });
  const entries = useQuery({
    queryKey: [...AUDIT_KEY, search],
    queryFn: () => {
      const query = new URLSearchParams({ limit: String(ui.pageSize * 4) });
      if (search.action) query.set("action", search.action);
      if (search.subject) query.set("subject", search.subject);
      return api.getJson<AuditEntry[]>("admin", `audit?${query.toString()}`);
    },
  });
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setSearch({ action: draft.action.trim(), subject: draft.subject.trim() });
  };
  const rows = entries.data ?? [];
  return (
    <div className="space-y-4">
      <form aria-label="Search the audit trail" onSubmit={submit}>
        <Toolbar label="Audit filters">
          <Field label="Action starts with" hint="e.g. governance.tool or governance.approval">
            <input className={controlClass} value={draft.action} onChange={(e) => setDraft({ ...draft, action: e.target.value })} />
          </Field>
          <Field label="Subject">
            <input className={controlClass} value={draft.subject} onChange={(e) => setDraft({ ...draft, subject: e.target.value })} />
          </Field>
          <Button type="submit">Search</Button>
        </Toolbar>
      </form>
      {entries.isError && <Alert>{errorText(entries.error)}</Alert>}
      <Card flush label="Audit entries">
        {!entries.isPending && rows.length === 0 ? (
          <EmptyState icon={ScrollText} title="No entries match" />
        ) : (
          <ScrollRegion label="Audit table">
            <table aria-label="Audit entries" aria-busy={entries.isPending} className={table.table}>
              <thead className={table.head}>
                <tr>
                  <th className={table.th}>When</th>
                  <th className={table.th}>Who</th>
                  <th className={table.th}>Action</th>
                  <th className={table.th}>Subject</th>
                  <th className={table.th}>Details</th>
                </tr>
              </thead>
              <tbody>
                {entries.isPending ? (
                  <LoadingRows columns={5} />
                ) : (
                  rows.map((e) => (
                    <tr key={e.entry_id} className={table.row}>
                      <td className={`${table.td} whitespace-nowrap`}>{formatTime(e.at, ui.defaultLocale)}</td>
                      <td className={table.td}>{who(e.actor)}</td>
                      <th scope="row" className={`${table.td} text-left font-mono text-xs font-normal`}>
                        {e.action}
                      </th>
                      <td className={`${table.td} max-w-48 truncate font-mono text-xs`} title={e.subject}>
                        {e.subject}
                      </td>
                      <td className={`${table.td} max-w-md text-xs text-muted`}>
                        {e.note && <span className="block text-fg">{e.note}</span>}
                        <code className="break-all">{JSON.stringify(e.details)}</code>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </ScrollRegion>
        )}
      </Card>
    </div>
  );
}
