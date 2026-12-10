import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { KeyRound, Lock, Pencil, Power, UserPlus, Users, X } from "lucide-react";
import { useMemo, useState, type FormEvent } from "react";

import { useApi } from "../../api";
import { ROLES, useAuth, type Role, type UserView } from "../../auth";
import { useConfig } from "../../config";
import { AuditPanel, PolicyPanel, TokensPanel } from "./GovernancePanels";
import { CostsPanel } from "./CostsPanel";
import { SkillsPanel } from "./SkillsPanel";
import { TaskMonitor } from "./TaskMonitor";
import { Alert, Badge, Button, Card, controlClass, EmptyState, errorText, Field, formatCount, formatTime, Loading, LoadingRows, PageHeader, ScrollRegion, SearchInput, Segmented, Select, StatTile, table, Tabs, Toolbar, type Tone } from "../../ui";

interface RoleMappings {
  default_db_role: string;
  mappings: Partial<Record<Role, string>>;
}

const USERS_KEY = ["auth", "users"];
const MAPPINGS_KEY = ["auth", "role-mappings"];
const ALL = "";

type AccountState = "active" | "locked" | "inactive";
type StateFilter = "all" | AccountState;
type AdminTab = "users" | "roles" | "tokens" | "policy" | "audit" | "tasks" | "skills" | "costs";

const STATE_LABEL: Record<AccountState, string> = { active: "Active", locked: "Locked", inactive: "Inactive" };
const STATE_TONE: Record<AccountState, Tone> = { active: "success", locked: "warning", inactive: "neutral" };

/** API sub-paths, joined so no path literal appears in components. */
const userPath = (userId: string, ...rest: string[]) =>
  ["users", encodeURIComponent(userId), ...rest].join("/");

const roleLabel = (role: string) => role.replaceAll("_", " ");

function accountState(user: UserView): AccountState {
  if (!user.is_active) return "inactive";
  return user.locked_until !== null && new Date(user.locked_until) > new Date() ? "locked" : "active";
}

function RolePicker({
  value,
  onChange,
  legend,
}: {
  value: Role[];
  onChange: (roles: Role[]) => void;
  legend: string;
}) {
  return (
    <fieldset className="flex flex-col gap-1.5">
      <legend className="mb-1.5 text-xs font-medium text-muted">{legend}</legend>
      <div className="flex flex-wrap gap-x-4 gap-y-2">
        {ROLES.map((role) => (
          <label key={role} className="flex items-center gap-1.5 text-sm text-fg">
            <input
              type="checkbox"
              className="accent-accent"
              checked={value.includes(role)}
              onChange={(e) => onChange(e.target.checked ? [...value, role] : value.filter((r) => r !== role))}
            />
            {role}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

const splitDomains = (text: string) =>
  text
    .split(",")
    .map((d) => d.trim())
    .filter(Boolean);

function CreateUserForm({ onClose }: { onClose: () => void }) {
  const api = useApi();
  const queries = useQueryClient();
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [roles, setRoles] = useState<Role[]>(["viewer"]);
  const [domains, setDomains] = useState("");
  const create = useMutation({
    mutationFn: () =>
      api.postJson<UserView>("auth", "users", {
        email,
        display_name: name,
        password,
        roles,
        domains: splitDomains(domains),
      }),
    onSuccess: async () => {
      setEmail("");
      setName("");
      setPassword("");
      setRoles(["viewer"]);
      setDomains("");
      await queries.invalidateQueries({ queryKey: USERS_KEY });
    },
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }

  return (
    <form onSubmit={submit} aria-label="New user" className="rounded-lg border border-border bg-surface shadow-xs">
      <div className="flex items-center justify-between border-b border-border px-4 py-3">
        <div>
          <h2 className="text-base font-semibold text-fg">New user</h2>
          <p className="text-xs text-muted">They must change the temporary password at first sign-in.</p>
        </div>
        <Button variant="ghost" size="sm" icon={X} onClick={onClose} aria-label="Close the new user form" />
      </div>
      <div className="space-y-4 p-4">
        <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
          <Field label="Email">
            <input className={`${controlClass} w-full`} type="email" required value={email}
              onChange={(e) => setEmail(e.target.value)} />
          </Field>
          <Field label="Name">
            <input className={`${controlClass} w-full`} required value={name}
              onChange={(e) => setName(e.target.value)} />
          </Field>
          <Field label="Temporary password">
            <input className={`${controlClass} w-full`} type="password" autoComplete="new-password" required
              value={password} onChange={(e) => setPassword(e.target.value)} />
          </Field>
        </div>
        <RolePicker legend="Roles for the new user" value={roles} onChange={setRoles} />
        {roles.includes("domain_head") && (
          <Field label="Domains headed (comma-separated)">
            <input className={`${controlClass} w-full max-w-md`} value={domains} onChange={(e) => setDomains(e.target.value)} />
          </Field>
        )}
        {create.isError && <Alert>{errorText(create.error)}</Alert>}
      </div>
      <div className="flex justify-end gap-2 border-t border-border bg-surface-muted/40 px-4 py-2.5">
        <Button onClick={onClose}>Cancel</Button>
        <Button type="submit" variant="primary" icon={UserPlus} disabled={create.isPending || roles.length === 0}>
          Create user
        </Button>
      </div>
    </form>
  );
}

function UserRow({ user, self }: { user: UserView; self: boolean }) {
  const api = useApi();
  const queries = useQueryClient();
  const { ui } = useConfig();
  const [editing, setEditing] = useState(false);
  const [roles, setRoles] = useState<Role[]>(user.roles);
  const [domains, setDomains] = useState(user.domains.join(", "));
  const [resetting, setResetting] = useState(false);
  const [newPassword, setNewPassword] = useState("");

  const refresh = () => queries.invalidateQueries({ queryKey: USERS_KEY });
  const patch = useMutation({
    mutationFn: (changes: Record<string, unknown>) =>
      api.patchJson<UserView>("auth", userPath(user.user_id), changes),
    onSuccess: async () => {
      setEditing(false);
      await refresh();
    },
  });
  const unlock = useMutation({
    mutationFn: () => api.postJson<UserView>("auth", userPath(user.user_id, "unlock")),
    onSuccess: refresh,
  });
  const reset = useMutation({
    mutationFn: () =>
      api.postJson<UserView>("auth", userPath(user.user_id, "password"), { new_password: newPassword }),
    onSuccess: async () => {
      setResetting(false);
      setNewPassword("");
      await refresh();
    },
  });

  const state = accountState(user);
  const error = errorText(patch.error ?? unlock.error ?? reset.error);

  return (
    <tr className={table.row}>
      <td className={table.td}>
        <div className="flex items-center gap-2.5">
          <span aria-hidden className="flex size-8 shrink-0 items-center justify-center rounded-full bg-surface-muted text-xs font-semibold text-fg ring-1 ring-border">
            {user.display_name.slice(0, 2).toUpperCase()}
          </span>
          <div className="min-w-0">
            <div className="flex items-center gap-1.5 font-medium text-fg">
              {user.display_name}
              {self && <Badge tone="accent">you</Badge>}
            </div>
            <div className="truncate text-xs text-muted">{user.email}</div>
          </div>
        </div>
      </td>
      <td className={table.td}>
        {editing ? (
          <div className="space-y-2">
            <RolePicker legend={`Roles for ${user.email}`} value={roles} onChange={setRoles} />
            {roles.includes("domain_head") && (
              <input aria-label="Domains headed" className={controlClass} value={domains}
                onChange={(e) => setDomains(e.target.value)} />
            )}
          </div>
        ) : (
          <div className="flex flex-wrap gap-1">
            {user.roles.map((role) => (
              <Badge key={role} tone={role === "admin" ? "accent" : "neutral"}>
                {role}
              </Badge>
            ))}
            {user.domains.length > 0 && <span className="text-xs text-muted">({user.domains.join(", ")})</span>}
          </div>
        )}
      </td>
      <td className={table.td}>
        <Badge tone={STATE_TONE[state]} dot>
          {STATE_LABEL[state]}
        </Badge>
        {user.must_change_password && <div className="mt-1 text-xs text-muted">Must change password</div>}
      </td>
      <td className={`${table.td} text-xs whitespace-nowrap text-muted`}>{formatTime(user.last_login_at, ui.defaultLocale)}</td>
      <td className={`${table.td} space-y-2`}>
        <div className="flex flex-wrap justify-end gap-1.5">
          {editing ? (
            <>
              <Button size="sm" onClick={() => setEditing(false)}>
                Cancel
              </Button>
              <Button size="sm" variant="primary" disabled={roles.length === 0 || patch.isPending}
                onClick={() => patch.mutate({ roles, domains: roles.includes("domain_head") ? splitDomains(domains) : [] })}>
                Save
              </Button>
            </>
          ) : (
            <Button size="sm" icon={Pencil} onClick={() => setEditing(true)}>
              Edit roles
            </Button>
          )}
          {state === "locked" && (
            <Button size="sm" icon={Lock} onClick={() => unlock.mutate()}>
              Unlock
            </Button>
          )}
          {!self && (
            <Button size="sm" icon={Power} variant={user.is_active ? "danger" : "secondary"}
              onClick={() => patch.mutate({ is_active: !user.is_active })}>
              {user.is_active ? "Deactivate" : "Activate"}
            </Button>
          )}
          <Button size="sm" icon={KeyRound} onClick={() => setResetting(!resetting)}>
            Reset password
          </Button>
        </div>
        {resetting && (
          <div className="flex justify-end gap-2">
            <input aria-label={`New password for ${user.email}`} className={controlClass} type="password"
              autoComplete="new-password" value={newPassword} onChange={(e) => setNewPassword(e.target.value)} />
            <Button size="sm" variant="primary" disabled={!newPassword || reset.isPending} onClick={() => reset.mutate()}>
              Set
            </Button>
          </div>
        )}
        {error && <Alert>{error}</Alert>}
      </td>
    </tr>
  );
}

function UsersPanel({ users, loading, me }: { users: UserView[]; loading: boolean; me: string | undefined }) {
  const [search, setSearch] = useState("");
  const [role, setRole] = useState(ALL);
  const [state, setState] = useState<StateFilter>("all");
  const count = (s: AccountState) => users.filter((u) => accountState(u) === s).length;
  const needle = search.trim().toLowerCase();
  const shown = users.filter(
    (u) =>
      (!needle || u.email.toLowerCase().includes(needle) || u.display_name.toLowerCase().includes(needle)) &&
      (role === ALL || u.roles.includes(role as Role)) &&
      (state === "all" || accountState(u) === state),
  );
  return (
    <div className="space-y-4">
      <Toolbar>
        <SearchInput label="Search users" value={search} onChange={setSearch} placeholder="Name or email" className="w-72" />
        <Select
          label="Role"
          value={role}
          onChange={setRole}
          options={[{ value: ALL, label: "All roles" }, ...ROLES.map((r) => ({ value: r, label: roleLabel(r) }))]}
          className="w-48"
        />
        <Segmented<StateFilter>
          label="Status"
          value={state}
          onChange={setState}
          options={[
            { value: "all", label: "All", count: users.length },
            { value: "active", label: "Active", count: count("active") },
            { value: "locked", label: "Locked", count: count("locked") },
            { value: "inactive", label: "Inactive", count: count("inactive") },
          ]}
        />
      </Toolbar>
      <Card title="Users" description={`${shown.length} of ${users.length} shown`} flush>
        <ScrollRegion label="Users table">
          <table className={table.table}>
            <thead className={table.head}>
              <tr>
                <th className={table.th}>User</th>
                <th className={table.th}>Roles</th>
                <th className={table.th}>Status</th>
                <th className={table.th}>Last sign-in</th>
                <th className={`${table.th} text-right`}>Actions</th>
              </tr>
            </thead>
            <tbody>
              {loading && <LoadingRows columns={5} rows={3} />}
              {shown.map((user) => (
                <UserRow key={user.user_id} user={user} self={user.user_id === me} />
              ))}
            </tbody>
          </table>
          {!loading && shown.length === 0 && (
            <EmptyState icon={Users} title="No user matches">
              Clear the search or choose another filter.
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
          <code>{data.default_db_role}</code>. Changes apply at each user&apos;s next token refresh.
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

/** Admin: users (create, roles and domains, activate, unlock, reset password) and the
 * app-role to database-role mapping. */
export function UsersAdminPage() {
  const api = useApi();
  const auth = useAuth();
  const { ui } = useConfig();
  const [tab, setTab] = useState<AdminTab>("users");
  const [creating, setCreating] = useState(false);
  const users = useQuery({
    queryKey: USERS_KEY,
    queryFn: () => api.getJson<UserView[]>("auth", "users"),
  });
  const data = useMemo(() => users.data ?? [], [users.data]);
  const count = (s: AccountState) => data.filter((u) => accountState(u) === s).length;

  return (
    <section className="space-y-6">
      <PageHeader
        title="Administration"
        description="Who can sign in and as which database role; the tool policy, tool tokens and the kill switch; the audit trail; the tasks agents run; the skills they work with; and what the model calls cost."
        actions={
          tab === "users" && (
            <Button variant="primary" icon={UserPlus} onClick={() => setCreating(true)} disabled={creating}>
              New user
            </Button>
          )
        }
      />
      <Tabs<AdminTab>
        label="Administration"
        value={tab}
        onChange={setTab}
        tabs={[
          { value: "users", label: "Users", count: data.length },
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
          <StatTile label="Users" value={formatCount(data.length, ui.defaultLocale)} />
          <StatTile label="Active" value={formatCount(count("active"), ui.defaultLocale)} tone="success" />
          <StatTile label="Locked" value={formatCount(count("locked"), ui.defaultLocale)} tone={count("locked") ? "warning" : "neutral"} />
          <StatTile
            label="Must change password"
            value={formatCount(data.filter((u) => u.must_change_password).length, ui.defaultLocale)}
            tone="accent"
          />
        </div>
      )}
      {tab === "users" && creating && <CreateUserForm onClose={() => setCreating(false)} />}
      {tab === "users" && users.isError && <Alert>{errorText(users.error)}</Alert>}
      {tab === "users" && <UsersPanel users={data} loading={users.isPending} me={auth.me?.user_id} />}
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
