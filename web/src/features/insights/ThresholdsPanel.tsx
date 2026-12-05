import { useMutation, useQueryClient, type UseQueryResult } from "@tanstack/react-query";
import { RotateCcw, Save } from "lucide-react";
import { useState, type FormEvent } from "react";

import { useApi } from "../../api";
import { Alert, Badge, Button, Card, controlClass, errorText, Field, Loading, ScrollRegion, subPath, table } from "../../ui";
import { THRESHOLD_LABEL, THRESHOLDS_KEY, type DomainThresholds, type Thresholds, type ThresholdsView } from "./api";
import { VERDICT_TONE } from "./FindingPanel";

const KEYS = ["min_sample", "max_freshness_h", "min_confidence"] as const;

function Editor({ row, defaults }: { row: DomainThresholds; defaults: Thresholds }) {
  const api = useApi();
  const client = useQueryClient();
  const [values, setValues] = useState<Record<keyof Thresholds, string>>({
    min_sample: String(row.thresholds.min_sample),
    max_freshness_h: String(row.thresholds.max_freshness_h),
    min_confidence: String(row.thresholds.min_confidence),
  });
  const [note, setNote] = useState("");
  const [saved, setSaved] = useState<string | null>(null);
  const done = (view: ThresholdsView, text: string) => {
    client.setQueryData(THRESHOLDS_KEY, view);
    setSaved(text);
    setNote("");
  };
  const save = useMutation({
    mutationFn: () => {
      const changes: Record<string, number | null> = {};
      for (const key of KEYS) {
        const value = Number(values[key]);
        if (value !== row.thresholds[key]) changes[key] = value === defaults[key] ? null : value;
      }
      return api.putJson<ThresholdsView>("insights", subPath("thresholds", row.domain), { ...changes, note });
    },
    onSuccess: (view) => done(view, `Saved Laya's thresholds for ${row.domain}.`),
  });
  const reset = useMutation({
    mutationFn: () => api.request<ThresholdsView>("DELETE", "insights", subPath("thresholds", row.domain)),
    onSuccess: (view) => {
      setValues({
        min_sample: String(defaults.min_sample),
        max_freshness_h: String(defaults.max_freshness_h),
        min_confidence: String(defaults.min_confidence),
      });
      done(view, `${row.domain} is back on the defaults.`);
    },
  });
  return (
    <form aria-label={`Thresholds for ${row.domain}`} onSubmit={(e: FormEvent) => e.preventDefault()} className="space-y-3">
      <div className="grid gap-3 sm:grid-cols-3">
        {KEYS.map((key) => (
          <Field key={key} label={THRESHOLD_LABEL[key]} hint={`Default ${defaults[key]}`}>
            <input
              type="number"
              step={key === "min_confidence" ? "0.05" : "1"}
              className={controlClass}
              value={values[key]}
              onChange={(e) => setValues({ ...values, [key]: e.target.value })}
            />
          </Field>
        ))}
      </div>
      <Field label="Why" hint="Kept in the audit log with the values before and after.">
        <input className={controlClass} value={note} onChange={(e) => setNote(e.target.value)} />
      </Field>
      {(save.isError || reset.isError) && <Alert>{errorText(save.error ?? reset.error)}</Alert>}
      {saved && (
        <Alert tone="success" role="status">
          {saved}
        </Alert>
      )}
      <div className="flex flex-wrap gap-2">
        <Button variant="primary" disabled={save.isPending} onClick={() => save.mutate()}>
          <Save aria-hidden className="size-4" />
          Save
        </Button>
        <Button disabled={reset.isPending || row.overridden.length === 0} onClick={() => reset.mutate()}>
          <RotateCcw aria-hidden className="size-4" />
          Back to defaults
        </Button>
      </div>
    </form>
  );
}

/** Laya's thresholds per domain (read by everyone; each Domain Head edits their own) and her rules. */
export function ThresholdsPanel({ view }: { view: UseQueryResult<ThresholdsView> }) {
  if (view.isPending) return <Loading />;
  if (view.isError) return <Alert>{errorText(view.error)}</Alert>;
  const { defaults, domains, rules, rules_version } = view.data;
  const editable = domains.filter((d) => d.can_edit);
  return (
    <div className="space-y-6">
      <Card flush label="Thresholds by domain">
        <ScrollRegion label="Thresholds by domain">
          <table aria-label="Thresholds" className={table.table}>
            <thead className={table.head}>
              <tr>
                <th className={table.th}>Domain</th>
                {KEYS.map((k) => (
                  <th key={k} className={table.th}>
                    {THRESHOLD_LABEL[k]}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {domains.map((d) => (
                <tr key={d.domain} className={table.row}>
                  <th scope="row" className={`${table.td} text-left font-medium`}>
                    {d.domain}
                  </th>
                  {KEYS.map((k) => (
                    <td key={k} className={table.td}>
                      {d.thresholds[k]}
                      {d.overridden.includes(k) && (
                        <span className="ml-2">
                          <Badge tone="accent">set by Domain Head</Badge>
                        </span>
                      )}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </ScrollRegion>
      </Card>
      {editable.map((row) => (
        <Card key={row.domain} title={`Your domain: ${row.domain}`} description="As its Domain Head you set the bar Laya judges its findings by.">
          <Editor row={row} defaults={defaults} />
        </Card>
      ))}
      <Card title="Laya's rules" description={`Every matching rule counts; reject beats hold beats approve. Money is never approved by Laya alone. ${rules_version}`}>
        <ul className="space-y-2 text-sm">
          {rules.map((r) => (
            <li key={r.id} className="flex items-baseline gap-2">
              <Badge tone={VERDICT_TONE[r.verdict]}>{r.verdict}</Badge>
              <span className="min-w-0">
                <code className="mr-2 text-xs">{r.id}</code>
                <span className="text-muted">{r.reason}</span>
              </span>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}
