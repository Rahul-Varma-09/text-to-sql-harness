import { Eye, EyeOff, LockKeyhole, UserRound } from "lucide-react";
import { useState, type FormEvent, type InputHTMLAttributes, type ReactNode } from "react";
import { Navigate, useLocation, useNavigate } from "react-router";

import { ApiError } from "../api";
import { useConfig } from "../config";
import { useAppearance, type Appearance } from "../app/appearance";
import { Alert, Button, Card, controlClass, Field, PageHeader, Segmented } from "../ui";
import hero from "../assets/login/hero.webp";
import logo from "../assets/login/logo.webp";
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

const BRAND = "#1a7738";

interface FormState {
  email: string;
  setEmail: (v: string) => void;
  password: string;
  setPassword: (v: string) => void;
  shown: boolean;
  toggleShown: () => void;
  error: string | null;
  busy: boolean;
  submit: (event: FormEvent) => void;
}

function useLoginForm(): FormState {
  const auth = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [shown, setShown] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setError(null);
    auth
      .login(email, password)
      .catch((caught: unknown) => setError(message(caught, "Sign-in failed. Try again.")))
      .finally(() => setBusy(false));
  };
  return { email, setEmail, password, setPassword, shown, toggleShown: () => setShown((s) => !s), error, busy, submit };
}

/** One labelled field: the label above, an icon inside on the left. */
function LoginField({
  id,
  label,
  icon: Icon,
  trailing,
  ...input
}: { id: string; label: string; icon: typeof UserRound; trailing?: ReactNode } & InputHTMLAttributes<HTMLInputElement>) {
  return (
    <div className="space-y-1.5">
      <label htmlFor={id} className="block text-sm font-medium text-[#1f2937]">
        {label}
      </label>
      <div className="flex h-11 items-center gap-2.5 rounded-lg border border-[#d1d5db] bg-white px-3.5 shadow-[0_1px_2px_rgb(16_24_40/0.05)] transition focus-within:border-[#1a7738] focus-within:ring-4 focus-within:ring-[#1a7738]/15">
        <Icon aria-hidden className="size-[18px] shrink-0 text-[#6b7280]" />
        <input
          id={id}
          className="h-full min-w-0 flex-1 bg-transparent text-[15px] text-[#111827] outline-none placeholder:text-[#9ca3af]"
          {...input}
        />
        {trailing}
      </div>
    </div>
  );
}

function LoginCard({ form, title }: { form: FormState; title: string }) {
  return (
    <div className="w-full max-w-[440px] rounded-2xl bg-white px-8 py-10 shadow-[0_24px_48px_-12px_rgb(16_24_40/0.18)] ring-1 ring-black/5 sm:px-10">
      <div className="flex flex-col items-center text-center">
        <img src={logo} alt="DMart Ready" className="h-[72px] w-auto mix-blend-multiply" />
        <p className="mt-3 text-sm font-medium tracking-wide text-[#4b5563]">Enterprise AI for Retail &amp; Commerce</p>
        <h1 className="mt-8 text-2xl font-semibold tracking-tight text-[#111827]">Welcome back</h1>
        <p className="mt-1.5 text-[15px] text-[#6b7280]">Sign in to your {title} account</p>
      </div>
      <form onSubmit={form.submit} className="mt-8 space-y-5" aria-label="Sign in" noValidate={false}>
        <LoginField
          id="login-email"
          label="Email"
          icon={UserRound}
          type="email"
          autoComplete="username"
          placeholder="you@company.com"
          required
          value={form.email}
          onChange={(e) => form.setEmail(e.target.value)}
        />
        <LoginField
          id="login-password"
          label="Password"
          icon={LockKeyhole}
          type={form.shown ? "text" : "password"}
          autoComplete="current-password"
          placeholder="Enter your password"
          required
          value={form.password}
          onChange={(e) => form.setPassword(e.target.value)}
          trailing={
            <button
              type="button"
              onClick={form.toggleShown}
              aria-label={form.shown ? "Hide password" : "Show password"}
              aria-pressed={form.shown}
              className="-mr-1.5 flex size-8 shrink-0 items-center justify-center rounded-md text-[#6b7280] hover:bg-[#f3f4f6] hover:text-[#111827] focus-visible:outline-2 focus-visible:outline-[#1a7738]"
            >
              {form.shown ? <Eye aria-hidden className="size-[18px]" /> : <EyeOff aria-hidden className="size-[18px]" />}
            </button>
          }
        />
        {form.error && <Alert>{form.error}</Alert>}
        <button
          type="submit"
          disabled={form.busy}
          style={{ backgroundColor: BRAND }}
          className="flex h-11 w-full items-center justify-center rounded-lg text-[15px] font-semibold text-white shadow-[0_1px_2px_rgb(16_24_40/0.1)] transition hover:brightness-95 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#1a7738] disabled:cursor-wait disabled:opacity-75"
        >
          {form.busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
      <p className="mt-6 text-center text-[13px] text-[#6b7280]">Trouble signing in? Contact your administrator.</p>
    </div>
  );
}

export function LoginPage() {
  const auth = useAuth();
  const { ui } = useConfig();
  const location = useLocation();
  const form = useLoginForm();

  const from = (location.state as { from?: string } | null)?.from ?? "/";
  if (auth.status === "authenticated") return <Navigate to={from} replace />;

  return (
    <main className="flex min-h-screen bg-[#e0f4ec] font-sans antialiased">
      <img
        src={hero}
        alt={`${ui.appTitle}: turn business data into decisions. Ask in natural language, get trusted insights, powered by your business data, secure and governed.`}
        className="hidden h-screen w-auto shrink-0 select-none lg:sticky lg:top-0 lg:block"
        draggable={false}
      />
      <div className="flex flex-1 items-center justify-center px-4 py-10 sm:px-8">
        <LoginCard form={form} title={ui.appTitle} />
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
