import { useEffect, useState, type FormEvent } from "react";
import { KeyRound, LogOut, Lock, ShieldAlert, ShieldCheck, Zap } from "lucide-react";
import { api, ApiError, type AuthStatus, type Problem } from "./api";
import { Button, Card, ErrorBox, Field, PageHeader, inputClass } from "./ui";
import { AupNote } from "./Aup";

/** Full-screen first-password setup, shown while the server has no admin password. */
function SetupForm({ status, onDone }: { status: AuthStatus; onDone: (s: AuthStatus) => void }) {
  const [token, setToken] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [problems, setProblems] = useState<Problem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setProblems([]);
    setError(null);
    if (next !== again) {
      setProblems([{ field: "again", message: "The two passwords differ." }]);
      return;
    }
    setBusy(true);
    try {
      onDone(await api.setPassword("", next, token.trim()));
    } catch (err) {
      if (err instanceof ApiError) {
        setProblems(err.problems);
        setError(err.problems.length ? null : err.message);
      } else setError(String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <form onSubmit={submit} className="w-full max-w-md space-y-5 rounded-2xl border border-line bg-panel/90 p-8 shadow-[0_0_80px_-10px_rgba(31,182,255,0.25)]">
      <div className="flex items-center gap-3">
        <span className="grid h-10 w-10 place-items-center rounded-lg border border-bolt/40 bg-bolt/10">
          <Zap className="bolt-glow h-5 w-5 text-bolt" />
        </span>
        <span className="leading-none">
          <span className="block font-display text-2xl font-bold tracking-[0.04em] text-white">Senko</span>
          <span className="mt-1 block text-xs text-slate-500">AI pentest console</span>
        </span>
      </div>
      <div>
        <h1 className="text-xl text-white">Set the admin password</h1>
        <p className="mt-1 text-sm text-slate-400">
          Senko is locked until it has a password. The setup token is in the server log: run{" "}
          <code className="text-slate-200">docker compose logs api</code> (or read <code className="text-slate-200">admin-setup-token</code> in the data folder).
        </p>
      </div>
      <Field label="Setup token" name="setup_token" problems={problems}>
        <input autoFocus autoComplete="off" spellCheck={false} className={inputClass} value={token} onChange={(e) => setToken(e.target.value)} />
      </Field>
      <Field label="New password" name="new" problems={problems} hint={`At least ${status.min_length} characters. A passphrase of a few words works well.`}>
        <input type="password" autoComplete="new-password" className={inputClass} value={next} onChange={(e) => setNext(e.target.value)} />
      </Field>
      <Field label="New password again" name="again" problems={problems}>
        <input type="password" autoComplete="new-password" className={inputClass} value={again} onChange={(e) => setAgain(e.target.value)} />
      </Field>
      <ErrorBox message={error} />
      <Button type="submit" disabled={busy || !token.trim() || !next}>
        <KeyRound className="h-4 w-4" /> {busy ? "Saving…" : "Set password and open Senko"}
      </Button>
      <p className="text-xs text-slate-500">
        Or set <code>SENKO_ADMIN_PASSWORD</code> in <code>.env</code> and run <code>docker compose up -d</code>.
      </p>
      <AupNote className="border-t border-line pt-4" />
    </form>
  );
}

/** Full-screen sign-in (or first-password setup) shown when this browser has no session. */
export function LoginPage({ status, onDone }: { status: AuthStatus; onDone: (s: AuthStatus) => void }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onDone(await api.login(password));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
      setPassword("");
    } finally {
      setBusy(false);
    }
  };

  if (status.setup_required) {
    return (
      <div className="senko-backdrop flex min-h-full items-center justify-center p-6">
        <SetupForm status={status} onDone={onDone} />
      </div>
    );
  }

  return (
    <div className="senko-backdrop flex min-h-full items-center justify-center p-6">
      <form onSubmit={submit} className="w-full max-w-sm space-y-5 rounded-2xl border border-line bg-panel/90 p-8 shadow-[0_0_80px_-10px_rgba(31,182,255,0.25)]">
        <div className="flex items-center gap-3">
          <span className="grid h-10 w-10 place-items-center rounded-lg border border-bolt/40 bg-bolt/10">
            <Zap className="bolt-glow h-5 w-5 text-bolt" />
          </span>
          <span className="leading-none">
            <span className="block font-display text-2xl font-bold tracking-[0.04em] text-white">Senko</span>
            <span className="mt-1 block text-xs text-slate-500">AI pentest console</span>
          </span>
        </div>
        <div>
          <h1 className="text-xl text-white">Sign in</h1>
          <p className="mt-1 text-sm text-slate-400">Enter the admin password to open Senko.</p>
        </div>
        <Field label="Admin password">
          <input
            type="password"
            autoFocus
            autoComplete="current-password"
            className={inputClass}
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </Field>
        <ErrorBox message={error} />
        <Button type="submit" disabled={busy || !password}>
          <Lock className="h-4 w-4" /> {busy ? "Checking…" : "Sign in"}
        </Button>
        <AupNote className="border-t border-line pt-4" />
      </form>
    </div>
  );
}

/** Security page: set, change or remove the admin password, sign out. */
export default function SecurityPage({ status, onChange }: { status: AuthStatus | null; onChange: (s: AuthStatus) => void }) {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [problems, setProblems] = useState<Problem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    setCurrent("");
    setNext("");
    setAgain("");
  }, [status?.enabled]);

  if (!status) return <Card className="text-sm text-slate-500">Loading…</Card>;
  const fail = (e: unknown) => {
    if (e instanceof ApiError) {
      setProblems(e.problems);
      setError(e.problems.length ? null : e.message);
    } else setError(String(e));
  };

  const save = async (e: FormEvent) => {
    e.preventDefault();
    setProblems([]);
    setError(null);
    setNotice(null);
    if (next !== again) {
      setProblems([{ field: "again", message: "The two new passwords differ." }]);
      return;
    }
    setBusy(true);
    try {
      onChange(await api.setPassword(current, next));
      setNotice(status.enabled ? "Password changed. Other browsers are signed out." : "Password set. Senko now asks for it.");
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!window.confirm("Remove the admin password? Anyone who can reach this port can then use Senko.")) return;
    setBusy(true);
    setProblems([]);
    setError(null);
    try {
      onChange(await api.clearPassword(current));
      setNotice("Password removed.");
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title="Security"
        meta="One admin password protects the web UI and the API. Run containers keep using their own per-task token."
      />

      <Card className="flex items-start gap-3">
        {status.enabled ? <ShieldCheck className="mt-0.5 h-5 w-5 text-bolt" /> : <ShieldAlert className="mt-0.5 h-5 w-5 text-amber-300" />}
        <div className="text-sm">
          {status.enabled ? (
            <p className="text-slate-200">
              The admin password is <b className="text-white">on</b>
              {status.env_managed ? " (set by SENKO_ADMIN_PASSWORD on the server)" : status.set_at ? ` since ${new Date(status.set_at).toLocaleString()}` : ""}.
              A sign-in lasts {status.session_hours} hours.
            </p>
          ) : (
            <p className="text-amber-200">
              No admin password: anyone who can reach this port can use Senko and start scans. Set one before you open Senko to your network.
            </p>
          )}
        </div>
        {status.enabled && (
          <Button kind="ghost" onClick={() => api.logout().then(onChange)}>
            <LogOut className="h-4 w-4" /> Sign out
          </Button>
        )}
      </Card>

      {status.env_managed ? (
        <Card className="text-sm text-slate-400">
          To change it, edit <code className="text-slate-200">SENKO_ADMIN_PASSWORD</code> in <code className="text-slate-200">.env</code> and run{" "}
          <code className="text-slate-200">docker compose up -d</code>.
        </Card>
      ) : (
        <form onSubmit={save}>
          <Card className="space-y-4">
            <h2 className="flex items-center gap-2 font-semibold text-white">
              <KeyRound className="h-4 w-4 text-bolt" /> {status.enabled ? "Change password" : "Set a password"}
            </h2>
            {status.enabled && (
              <Field label="Current password" name="current" problems={problems}>
                <input type="password" autoComplete="current-password" className={inputClass} value={current} onChange={(e) => setCurrent(e.target.value)} />
              </Field>
            )}
            <Field label="New password" name="new" problems={problems} hint={`At least ${status.min_length} characters. A passphrase of a few words works well.`}>
              <input type="password" autoComplete="new-password" className={inputClass} value={next} onChange={(e) => setNext(e.target.value)} />
            </Field>
            <Field label="New password again" name="again" problems={problems}>
              <input type="password" autoComplete="new-password" className={inputClass} value={again} onChange={(e) => setAgain(e.target.value)} />
            </Field>
            <ErrorBox message={error} />
            {notice && <p className="text-sm text-bolt-bright">{notice}</p>}
            <div className="flex flex-wrap gap-2">
              <Button type="submit" disabled={busy || !next}>
                <Lock className="h-4 w-4" /> {status.enabled ? "Change password" : "Set password"}
              </Button>
              {status.enabled && status.open_allowed && (
                <Button kind="danger" onClick={remove} disabled={busy || !current}>
                  Remove password
                </Button>
              )}
            </div>
            {status.enabled && status.open_allowed && <p className="text-xs text-slate-500">Removing the password needs the current password too.</p>}
          </Card>
        </form>
      )}
      <p className="text-xs text-slate-500">
        Forgot it? Set <code>SENKO_ADMIN_PASSWORD</code> in <code>.env</code> and restart: the server password wins and you can sign in with it.
      </p>
    </div>
  );
}
