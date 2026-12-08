import { Sparkles } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Navigate, useLocation, useNavigate } from "react-router";

import { ApiError } from "../api";
import { useConfig } from "../config";
import { useAppearance, type Appearance } from "../app/appearance";
import { Alert, Button, Card, controlClass, Field, PageHeader, Segmented } from "../ui";
import { useAuth } from "./AuthProvider";

const input = `${controlClass} h-9 w-full`;

function message(error: unknown, fallback: string): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return "Invalid email or password.";
    if (error.status === 429) return "Too many attempts. Wait a minute and try again.";
    return error.detail ?? fallback;
  }
  return fallback;
}

export function LoginPage() {
  const auth = useAuth();
  const { ui } = useConfig();
  const location = useLocation();
  const [email, setEmail] = useState("");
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
      await auth.login(email, password);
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
          <Field label="Email">
            <input className={input} type="email" autoComplete="username" required
              value={email} onChange={(e) => setEmail(e.target.value)} />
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

export function AccountPage() {
  const auth = useAuth();
  const config = useConfig();
  const minLength = config.auth.passwordMinLength;
  const navigate = useNavigate();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const forced = auth.me?.must_change_password ?? false;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setDone(false);
    if (next.length < minLength) return setError(`Use at least ${minLength} characters.`);
    if (next !== confirm) return setError("The new passwords don't match.");
    try {
      await auth.changePassword(current, next);
      setDone(true);
      setCurrent("");
      setNext("");
      setConfirm("");
      if (forced) void navigate(config.uiRoutes.status, { replace: true });
    } catch (caught) {
      setError(
        caught instanceof ApiError && caught.status === 403
          ? "Your current password is wrong."
          : message(caught, "Could not change the password."),
      );
    }
  }

  return (
    <section className="space-y-6">
      <PageHeader title="Account" description={auth.me ? `${auth.me.display_name} · ${auth.me.email}` : undefined} />
      {forced && <Alert tone="accent">Choose a new password before you continue.</Alert>}
      <Card title="Change password" description={`At least ${minLength} characters.`} className="max-w-lg">
        <form onSubmit={(event) => void submit(event)} className="space-y-4">
          <Field label="Current password">
            <input className={input} type="password" autoComplete="current-password" required
              value={current} onChange={(e) => setCurrent(e.target.value)} />
          </Field>
          <Field label="New password">
            <input className={input} type="password" autoComplete="new-password" required
              value={next} onChange={(e) => setNext(e.target.value)} />
          </Field>
          <Field label="Confirm new password">
            <input className={input} type="password" autoComplete="new-password" required
              value={confirm} onChange={(e) => setConfirm(e.target.value)} />
          </Field>
          {error && <Alert>{error}</Alert>}
          {done && <Alert tone="success">Password changed.</Alert>}
          <Button type="submit" variant="primary">
            Change password
          </Button>
        </form>
      </Card>
      <AppearanceCard />
    </section>
  );
}
