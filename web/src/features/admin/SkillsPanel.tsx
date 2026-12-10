/**
 * Admin, Skills (P9.9): every skill's versions from the registry, with their status, content
 * hash and eval scores; promote a candidate (or a retired version) past the eval gate, or
 * force it with a note; roll the active version back to the one before; withdraw a candidate.
 * Each change returns the registry as it now is.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpen, Undo2 } from "lucide-react";
import { useState, type FormEvent } from "react";

import { useApi } from "../../api";
import { useConfig } from "../../config";
import { Alert, Badge, Button, Card, controlClass, EmptyState, errorText, Field, formatTime, Loading, ScrollRegion, Segmented, subPath, table, type Tone } from "../../ui";
import { who } from "../approvals/api";
import { SkillMarkdown } from "./SkillMarkdown";
import { SKILLS_KEY, type SkillContent, type SkillsView, type SkillStatus, type SkillVersionView, type SkillView } from "./api";

const STATUS_TONE: Record<SkillStatus, Tone> = {
  active: "success",
  candidate: "accent",
  retired: "neutral",
  rolled_back: "warning",
  withdrawn: "neutral",
};

const PROMOTABLE: ReadonlySet<SkillStatus> = new Set(["candidate", "retired"]);

type Action =
  | { kind: "promote"; version: string }
  | { kind: "rollback" }
  | { kind: "withdraw"; version: string };

const ACTION_LABEL = { promote: "Promote", rollback: "Roll back", withdraw: "Withdraw" } as const;

function Scores({ version, locale }: { version: SkillVersionView; locale: string }) {
  const entries = Object.entries(version.eval_scores);
  if (!entries.length) return <span className="text-xs text-muted">not evaluated</span>;
  const number = new Intl.NumberFormat(locale, { maximumFractionDigits: 4 });
  return (
    <span className="space-y-0.5 text-xs">
      {entries.map(([metric, value]) => (
        <span key={metric} className="block">
          {metric} <span className="font-medium text-fg">{number.format(value)}</span>
        </span>
      ))}
      {version.eval_run && <span className="block text-subtle">{version.eval_run}</span>}
    </span>
  );
}

function ContentViewer({ name, version }: { name: string; version: string }) {
  const api = useApi();
  const content = useQuery({
    queryKey: [...SKILLS_KEY, name, version],
    queryFn: () => api.getJson<SkillContent>("admin", subPath("skills", name, version)),
  });
  const [view, setView] = useState<"preview" | "source">("preview");
  if (content.isError) return <Alert>{errorText(content.error)}</Alert>;
  if (!content.data) return <Loading />;
  return (
    <div className="space-y-2">
      <Segmented
        label={`Show ${name}@${version} as`}
        value={view}
        options={[
          { value: "preview", label: "Preview" },
          { value: "source", label: "Source" },
        ]}
        onChange={setView}
      />
      {view === "preview" ? (
        <SkillMarkdown source={content.data.content} label={`${name}@${version} preview`} />
      ) : (
        <pre aria-label={`${name}@${version} SKILL.md`} className="max-h-[32rem] overflow-auto rounded bg-surface-muted p-3 font-mono text-xs whitespace-pre-wrap text-fg">
          {content.data.content}
        </pre>
      )}
    </div>
  );
}

function ActionForm({
  skill,
  action,
  metric,
  onDone,
}: {
  skill: SkillView;
  action: Action;
  metric: string;
  onDone: () => void;
}) {
  const api = useApi();
  const client = useQueryClient();
  const [note, setNote] = useState("");
  const [force, setForce] = useState(false);
  const change = useMutation({
    mutationFn: () => {
      const body =
        action.kind === "promote"
          ? { version: action.version, note, force }
          : action.kind === "withdraw"
            ? { version: action.version, note }
            : { note };
      return api.postJson<SkillsView>("admin", subPath("skills", skill.name, action.kind), body);
    },
    onSuccess: (data) => {
      client.setQueryData(SKILLS_KEY, data);
      onDone();
    },
  });
  const target = action.kind === "rollback" ? `${skill.name}@${skill.active ?? ""}` : `${skill.name}@${action.version}`;
  const what =
    action.kind === "promote"
      ? `Make ${target} the active version${skill.active ? `; ${skill.name}@${skill.active} is retired` : ""}.`
      : action.kind === "rollback"
        ? `Take ${target} out; the version active before it is active again.`
        : `${target} will never be promoted.`;
  const submit = (event: FormEvent) => {
    event.preventDefault();
    change.mutate();
  };
  return (
    <form aria-label={`${ACTION_LABEL[action.kind]} ${target}`} onSubmit={submit} className="space-y-3 rounded-md border border-border bg-surface-muted/40 p-3">
      <p className="text-sm text-fg">{what}</p>
      <Field label="Note" hint={force ? "Required: why it is promoted past the eval gate" : "Optional; kept in the audit trail"}>
        <input className={`${controlClass} w-full`} value={note} onChange={(e) => setNote(e.target.value)} />
      </Field>
      {action.kind === "promote" && (
        <label className="flex items-center gap-2 text-sm text-fg">
          <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />
          Promote even if it scores worse on {metric} (or has no scores)
        </label>
      )}
      {change.isError && <Alert>{errorText(change.error)}</Alert>}
      <div className="flex gap-2">
        <Button type="submit" variant={action.kind === "promote" ? "primary" : "danger"} disabled={change.isPending || (force && !note.trim())}>
          {ACTION_LABEL[action.kind]}
        </Button>
        <Button onClick={onDone} disabled={change.isPending}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

function SkillCard({ skill, metric }: { skill: SkillView; metric: string }) {
  const { ui } = useConfig();
  const [action, setAction] = useState<Action | null>(null);
  const [reading, setReading] = useState<string | null>(null);
  // the registry rolls back to a version that was active before: a retired one
  const canRollBack = skill.active !== null && skill.versions.some((v) => v.status === "retired" && v.activated_at !== null);
  const stale = skill.in_use !== null && skill.active !== null && skill.in_use !== `${skill.name}@${skill.active}`;
  return (
    <Card
      title={<span className="font-mono">{skill.name}</span>}
      label={`Skill ${skill.name}`}
      description={
        skill.active ? `Active: ${skill.active}${skill.in_use ? ` · in use: ${skill.in_use}` : " · not used by the pipeline"}` : "No active version"
      }
      actions={
        canRollBack && (
          <Button size="sm" variant="danger" icon={Undo2} disabled={action !== null} onClick={() => setAction({ kind: "rollback" })}>
            Roll back
          </Button>
        )
      }
      flush
    >
      {stale && (
        <div className="p-3">
          <Alert tone="accent">This API still uses {skill.in_use}; it moves to the active version on its next refresh.</Alert>
        </div>
      )}
      {action && (
        <div className="p-3">
          <ActionForm skill={skill} action={action} metric={metric} onDone={() => setAction(null)} />
        </div>
      )}
      <ScrollRegion label={`${skill.name} versions table`}>
        <table aria-label={`${skill.name} versions`} className={table.table}>
          <thead className={table.head}>
            <tr>
              <th className={table.th}>Version</th>
              <th className={table.th}>Status</th>
              <th className={table.th}>Eval scores</th>
              <th className={table.th}>Registered</th>
              <th className={table.th}>Active from</th>
              <th className={table.th}>
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {skill.versions.map((v) => (
              <tr key={v.version} className={table.row}>
                <th scope="row" className={`${table.td} text-left font-normal`}>
                  <span className="font-mono text-fg">{v.version}</span>
                  <span className="block font-mono text-xs text-subtle" title={v.content_hash}>
                    {v.content_hash.slice(0, 12)}
                  </span>
                </th>
                <td className={table.td}>
                  <Badge tone={STATUS_TONE[v.status]} dot>
                    {v.status.replaceAll("_", " ")}
                  </Badge>
                </td>
                <td className={table.td}>
                  <Scores version={v} locale={ui.defaultLocale} />
                </td>
                <td className={table.td}>
                  {formatTime(v.registered_at, ui.defaultLocale)}
                  <span className="block text-xs text-muted">by {who(v.registered_by)}</span>
                </td>
                <td className={table.td}>
                  {formatTime(v.activated_at, ui.defaultLocale)}
                  {v.retired_at && <span className="block text-xs text-muted">until {formatTime(v.retired_at, ui.defaultLocale)}</span>}
                </td>
                <td className={table.td}>
                  <div className="flex items-center justify-end gap-1 whitespace-nowrap">
                    {PROMOTABLE.has(v.status) && (
                      <Button
                        size="sm"
                        variant="primary"
                        disabled={action !== null}
                        aria-label={`Promote ${skill.name}@${v.version}`}
                        onClick={() => setAction({ kind: "promote", version: v.version })}
                      >
                        Promote
                      </Button>
                    )}
                    {v.status === "candidate" && (
                      <Button
                        size="sm"
                        disabled={action !== null}
                        aria-label={`Withdraw ${skill.name}@${v.version}`}
                        onClick={() => setAction({ kind: "withdraw", version: v.version })}
                      >
                        Withdraw
                      </Button>
                    )}
                    <Button
                      size="sm"
                      icon={BookOpen}
                      aria-label={`Read ${skill.name}@${v.version}`}
                      aria-pressed={reading === v.version}
                      onClick={() => setReading(reading === v.version ? null : v.version)}
                    >
                      Read
                    </Button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </ScrollRegion>
      {reading && (
        <div className="border-t border-border p-3">
          <ContentViewer name={skill.name} version={reading} />
        </div>
      )}
    </Card>
  );
}

export function SkillsPanel() {
  const api = useApi();
  const skills = useQuery({ queryKey: SKILLS_KEY, queryFn: () => api.getJson<SkillsView>("admin", "skills") });
  if (skills.isError) return <Alert>{errorText(skills.error)}</Alert>;
  if (!skills.data) return <Loading />;
  const { promote_metric: metric, promote_tolerance: tolerance } = skills.data;
  return (
    <div className="space-y-4">
      <p className="text-sm text-muted">
        Promoting needs eval scores, and a candidate may not score worse than the active version on <strong>{metric}</strong>{" "}
        by more than {tolerance} unless forced with a note. Every change is in the audit trail.
      </p>
      {skills.data.skills.length === 0 ? (
        <Card>
          <EmptyState icon={BookOpen} title="No skills registered">
            The API registers what its skills folder holds when it starts.
          </EmptyState>
        </Card>
      ) : (
        skills.data.skills.map((s) => <SkillCard key={s.name} skill={s} metric={metric} />)
      )}
    </div>
  );
}
