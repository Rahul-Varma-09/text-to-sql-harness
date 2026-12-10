import { Sparkles } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Navigate, useLocation } from "react-router";

import { ApiError } from "../api";
import { useConfig } from "../config";
import { useAppearance, type Appearance } from "../app/appearance";
import { Alert, Badge, Button, Card, controlClass, Field, formatTime, PageHeader, Segmented } from "../ui";
import { useAuth } from "./AuthProvider";

const input = `${controlClass} h-9 w-full`;

function message(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return error.detail ?? "Wrong user ID or password.";
    if (error.status === 403) return error.detail ?? "Your account has no access to this app.";
    if (error.status === 429) return "Too many attempts. Wait a few minutes and try again.";
    if (error.status === 503) return "The sign-in service isn't answering. Try again shortly.";
    return error.detail ?? fallback;
  }
  return fallback;
}

export function LoginPage() {
  const auth = useAuth();
  const { ui } = useConfig();
  const location = useLocation();
  const [userId, setUserId] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const from = (location.state as { from?: string } | null)?.from ?? "/";
  if (auth.status === "authenticated") return <Navigate to={from} replace />;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await auth.login(userId.trim(), password);
    } catch (caught) {
      setError(message(caught, "Sign-in failed. Try again."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="flex min-h-screen items-center justify-center bg-canvas bg-[radial-gradient(ellipse_at_top,var(--color-accent-soft),transparent_60%)] p-4">
      <div className="w-full max-w-md space-y-7">
        <div className="flex flex-col items-center gap-3 text-center">
          <span aria-hidden className="flex size-11 items-center justify-center rounded-xl bg-gradient-to-br from-accent to-accent-hover text-white shadow-lg ring-1 ring-white/10">
            <Sparkles className="size-5" />
          </span>
          <div className="space-y-1">
            <h1 className="text-2xl font-semibold tracking-tight text-fg">{ui.appTitle}</h1>
            <p className="text-sm text-muted">Sign in with your work account.</p>
          </div>
        </div>
        <form
          onSubmit={(event) => void submit(event)}
          className="space-y-5 rounded-xl border border-border bg-surface p-8 shadow-lg"
        >
          <Field label="User ID">
            <input className={input} type="text" autoComplete="username" autoCapitalize="none" spellCheck={false} required
              value={userId} onChange={(e) => setUserId(e.target.value)} />
          </Field>
          <Field label="Password">
            <input className={input} type="password" autoComplete="current-password" required
              value={password} onChange={(e) => setPassword(e.target.value)} />
          </Field>
          {error && <Alert>{error}</Alert>}
          <Button type="submit" variant="primary" className="h-9 w-full" disabled={busy}>
            {busy ? "Signing in…" : "Sign in"}
          </Button>
        </form>
      </div>
    </main>
  );
}

function AppearanceCard() {
  const [appearance, setAppearance] = useAppearance();
  return (
    <Card title="Appearance" description="For this browser. System follows your operating system's setting." className="max-w-lg">
      <Segmented<Appearance>
        label="Theme"
        value={appearance}
        onChange={setAppearance}
        options={[
          { value: "light", label: "Light" },
          { value: "dark", label: "Dark" },
          { value: "system", label: "System" },
        ]}
      />
    </Card>
  );
}

const roleLabel = (role: string) => role.replaceAll("_", " ");

/** The signed-in person as the enterprise service knows them, and what that gives them
 * here. Passwords and roles are managed in the enterprise directory, not in this app. */
export function AccountPage() {
  const { me } = useAuth();
  const { ui } = useConfig();
  if (!me) return null;
  const rows: [string, React.ReactNode][] = [
    ["User ID", <span className="font-mono">{me.user_id}</span>],
    ["City", me.city ?? "—"],
    ["Signed in", formatTime(me.logged_in_at, ui.defaultLocale)],
    ["Enterprise role", <span className="font-mono">{me.granted_by}</span>],
    [
      "Roles here",
      <span className="flex flex-wrap gap-1">
        {me.app_roles.map((role) => (
          <Badge key={role}>{roleLabel(role)}</Badge>
        ))}
      </span>,
    ],
    ["Domains", me.domains.length ? me.domains.join(", ") : "—"],
  ];
  return (
    <section className="space-y-6">
      <PageHeader title="Account" description={me.full_name} />
      <Card
        title="Profile"
        description="From your work account. Change your password or roles there; ask your administrator if something is wrong."
        className="max-w-lg"
      >
        <dl className="grid grid-cols-[max-content_1fr] gap-x-6 gap-y-2 text-sm">
          {rows.map(([label, value]) => (
            <div key={label} className="contents">
              <dt className="text-muted">{label}</dt>
              <dd className="text-fg">{value}</dd>
            </div>
          ))}
        </dl>
      </Card>
      <AppearanceCard />
    </section>
  );
}
