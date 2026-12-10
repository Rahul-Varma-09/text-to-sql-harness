import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Users } from "lucide-react";
import { useMemo, useState } from "react";

import { useApi } from "../../api";
import { ROLES, useAuth, type PersonView, type Role } from "../../auth";
import { useConfig } from "../../config";
import { AuditPanel, PolicyPanel, TokensPanel } from "./GovernancePanels";
import { CostsPanel } from "./CostsPanel";
import { SkillsPanel } from "./SkillsPanel";
import { TaskMonitor } from "./TaskMonitor";
import { Alert, Badge, Button, Card, controlClass, EmptyState, errorText, formatCount, formatTime, Loading, LoadingRows, PageHeader, ScrollRegion, SearchInput, Select, StatTile, table, Tabs, Toolbar } from "../../ui";

interface RoleMappings {
  default_db_role: string;
  mappings: Partial<Record<Role, string>>;
}

const USERS_KEY = ["auth", "users"];
const MAPPINGS_KEY = ["auth", "role-mappings"];
const ALL = "";

type AdminTab = "users" | "roles" | "tokens" | "policy" | "audit" | "tasks" | "skills" | "costs";

const roleLabel = (role: string) => role.replaceAll("_", " ");

/** Everyone who has signed in, with the roles their last sign-in gave them. Read only:
 * people and their roles come from the enterprise login service. */
function PeoplePanel({ people, loading, me }: { people: PersonView[]; loading: boolean; me: string | undefined }) {
  const { ui } = useConfig();
  const [search, setSearch] = useState("");
  const [role, setRole] = useState(ALL);
  const needle = search.trim().toLowerCase();
  const shown = people.filter(
    (p) => (!needle || p.display_name.toLowerCase().includes(needle)) && (role === ALL || p.roles.includes(role as Role)),
  );
  return (
    <div className="space-y-4">
      <Toolbar>
        <SearchInput label="Search people" value={search} onChange={setSearch} placeholder="Name" className="w-72" />
        <Select
          label="Role"
          value={role}
          onChange={setRole}
          options={[{ value: ALL, label: "All roles" }, ...ROLES.map((r) => ({ value: r, label: roleLabel(r) }))]}
          className="w-48"
        />
      </Toolbar>
      <Card
        title="People"
        description={`${shown.length} of ${people.length} shown. Accounts and roles are managed in the enterprise directory; this list fills in as people sign in.`}
        flush
      >
        <ScrollRegion label="People table">
          <table className={table.table}>
            <thead className={table.head}>
              <tr>
                <th className={table.th}>Person</th>
                <th className={table.th}>Roles</th>
                <th className={table.th}>Domains</th>
                <th className={table.th}>Last sign-in</th>
              </tr>
            </thead>
            <tbody>
              {loading && <LoadingRows columns={4} rows={3} />}
              {shown.map((person) => (
                <tr key={person.user_id} className={table.row}>
                  <th scope="row" className={`${table.td} text-left font-medium text-fg`}>
                    {person.display_name}
                    {person.user_id === me && <span className="ml-2 text-xs font-normal text-subtle">you</span>}
                  </th>
                  <td className={table.td}>
                    <span className="flex flex-wrap gap-1">
                      {person.roles.map((r) => (
                        <Badge key={r}>{roleLabel(r)}</Badge>
                      ))}
                    </span>
                  </td>
                  <td className={table.td}>{person.domains.length ? person.domains.join(", ") : "—"}</td>
                  <td className={table.td}>{formatTime(person.last_login_at, ui.defaultLocale)}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {!loading && shown.length === 0 && (
            <EmptyState icon={Users} title="No one matches">
              Clear the search or choose another role.
            </EmptyState>
          )}
        </ScrollRegion>
      </Card>
    </div>
  );
}

function RoleMappingsPanel() {
  const api = useApi();
  const queries = useQueryClient();
  const mappings = useQuery({
    queryKey: MAPPINGS_KEY,
    queryFn: () => api.getJson<RoleMappings>("auth", "role-mappings"),
  });
  const [drafts, setDrafts] = useState<Partial<Record<Role, string>>>({});
  const save = useMutation({
    mutationFn: ({ role, dbRole }: { role: Role; dbRole: string | null }) =>
      api.putJson<RoleMappings>("auth", ["role-mappings", role].join("/"), { db_role: dbRole }),
    onSuccess: (data, { role }) => {
      queries.setQueryData(MAPPINGS_KEY, data);
      setDrafts((d) => ({ ...d, [role]: undefined }));
    },
  });

  if (mappings.isPending) return <Loading>Loading role mappings…</Loading>;
  if (mappings.isError) return <Alert>{errorText(mappings.error)}</Alert>;
  const data = mappings.data;

  return (
    <Card
      title="Database roles"
      description={
        <>
          Queries run under the database role mapped to the user&apos;s strongest app role. Roles without a mapping use{" "}
          <code>{data.default_db_role}</code>. Changes apply to each user&apos;s next request.
        </>
      }
      flush
    >
      <table className={table.table}>
        <thead className={table.head}>
          <tr>
            <th className={table.th}>App role</th>
            <th className={table.th}>Database role</th>
            <th className={`${table.th} text-right`} />
          </tr>
        </thead>
        <tbody>
          {ROLES.map((role) => {
            const current = data.mappings[role] ?? "";
            const draft = drafts[role] ?? current;
            return (
              <tr key={role} className={table.row}>
                <th scope="row" className={`${table.td} text-left font-medium text-fg`}>
                  {role}
                  {!current && <span className="ml-2 text-xs font-normal text-subtle">default</span>}
                </th>
                <td className={table.td}>
                  <input aria-label={`Database role for ${role}`} className={`${controlClass} w-64 font-mono`}
                    placeholder={data.default_db_role} value={draft}
                    onChange={(e) => setDrafts((d) => ({ ...d, [role]: e.target.value }))} />
                </td>
                <td className={`${table.td} text-right`}>
                  <Button size="sm" variant="primary" disabled={draft === current || save.isPending}
                    onClick={() => save.mutate({ role, dbRole: draft.trim() || null })}>
                    Save
                  </Button>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {save.isError && (
        <div className="p-3">
          <Alert>{errorText(save.error)}</Alert>
        </div>
      )}
    </Card>
  );
}

/** Admin: who has signed in (read only) and the app-role to database-role mapping, then
 * governance, tasks, skills and costs. */
export function UsersAdminPage() {
  const api = useApi();
  const auth = useAuth();
  const { ui } = useConfig();
  const [tab, setTab] = useState<AdminTab>("users");
  const users = useQuery({
    queryKey: USERS_KEY,
    queryFn: () => api.getJson<PersonView[]>("auth", "users"),
  });
  const data = useMemo(() => users.data ?? [], [users.data]);
  const admins = data.filter((p) => p.roles.includes("admin")).length;

  return (
    <section className="space-y-6">
      <PageHeader
        title="Administration"
        description="Who has signed in and as which database role; the tool policy, tool tokens and the kill switch; the audit trail; the tasks agents run; the skills they work with; and what the model calls cost."
      />
      <Tabs<AdminTab>
        label="Administration"
        value={tab}
        onChange={setTab}
        tabs={[
          { value: "users", label: "People", count: data.length },
          { value: "roles", label: "Database roles" },
          { value: "tokens", label: "Tokens" },
          { value: "policy", label: "Policy" },
          { value: "audit", label: "Audit" },
          { value: "tasks", label: "Tasks" },
          { value: "skills", label: "Skills" },
          { value: "costs", label: "Costs" },
        ]}
      />
      {tab === "users" && users.isSuccess && (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <StatTile label="People" value={formatCount(data.length, ui.defaultLocale)} />
          <StatTile label="Administrators" value={formatCount(admins, ui.defaultLocale)} tone="accent" />
        </div>
      )}
      {tab === "users" && users.isError && <Alert>{errorText(users.error)}</Alert>}
      {tab === "users" && <PeoplePanel people={data} loading={users.isPending} me={auth.me?.subject_id} />}
      {tab === "roles" && <RoleMappingsPanel />}
      {tab === "tokens" && <TokensPanel />}
      {tab === "policy" && <PolicyPanel />}
      {tab === "audit" && <AuditPanel />}
      {tab === "tasks" && <TaskMonitor />}
      {tab === "skills" && <SkillsPanel />}
      {tab === "costs" && <CostsPanel names={Object.fromEntries(data.map((u) => [u.user_id, u.display_name]))} />}
    </section>
  );
}
