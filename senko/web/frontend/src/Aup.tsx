import { useEffect, useState } from "react";
import { ExternalLink, Scale, ShieldCheck, X, Zap } from "lucide-react";
import { api, ApiError, type AupStatus } from "./api";
import { Button, ErrorBox, cx } from "./ui";

/** The full policy (ACCEPTABLE_USE.md in the repository). */
export const AUP_URL = "https://github.com/themorajr/senko/blob/main/ACCEPTABLE_USE.md";

const POINTS: { title: string; body: string }[] = [
  {
    title: "Authorized targets only",
    body: "Test only systems you own, or systems whose owner gave you explicit written permission covering the targets, techniques and time window. Keep that permission on record.",
  },
  {
    title: "Stay within the permission",
    body: "No testing outside the agreed scope or window, no denial of service, no data destruction, and no collecting personal data or credentials beyond what the engagement needs.",
  },
  {
    title: "You are responsible",
    body: "AI agents make mistakes. Set a tight scope, keep the guard on, set a budget and watch your runs. You answer for every request Senko sends for you, and for following the law (such as Thailand's Computer-Related Crime Act and PDPA).",
  },
  {
    title: "No warranty, no liability",
    body: "Senko is provided “as is” (Apache-2.0). Findings can be wrong or incomplete. The authors and contributors of Senko and Strix do not endorse any use and are not liable for misuse, damage or data loss.",
  },
];

function Points() {
  return (
    <ol className="space-y-3">
      {POINTS.map((p, i) => (
        <li key={p.title} className="flex gap-3">
          <span className="mt-0.5 grid h-6 w-6 shrink-0 place-items-center rounded-md border border-bolt/40 bg-bolt/10 font-display text-xs font-semibold text-bolt-bright">
            {i + 1}
          </span>
          <span>
            <span className="block font-display text-sm font-semibold text-white">{p.title}</span>
            <span className="mt-0.5 block text-[13px] leading-relaxed text-slate-400">{p.body}</span>
          </span>
        </li>
      ))}
    </ol>
  );
}

function FullTextLink({ className }: { className?: string }) {
  return (
    <a href={AUP_URL} target="_blank" rel="noreferrer" className={cx("inline-flex items-center gap-1 text-bolt hover:text-bolt-bright hover:underline", className)}>
      Read the full policy <ExternalLink className="h-3.5 w-3.5" aria-hidden />
    </a>
  );
}

/** Full-screen, one-time acceptance shown after sign-in until the current policy version is accepted. */
export function AupGate({ status, onAccepted }: { status: AupStatus; onAccepted: (s: AupStatus) => void }) {
  const [agree, setAgree] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const accept = async () => {
    setBusy(true);
    setError(null);
    try {
      onAccepted(await api.acceptAup(status.version));
    } catch (err) {
      setError(err instanceof ApiError ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="senko-backdrop flex min-h-full items-center justify-center overflow-y-auto p-6">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="aup-title"
        className="w-full max-w-xl space-y-5 rounded-2xl border border-line bg-panel/90 p-8 shadow-[0_0_80px_-10px_rgba(31,182,255,0.25)]"
      >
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
          <h1 id="aup-title" className="text-xl text-white">
            Acceptable use
          </h1>
          <p className="mt-1 text-sm text-slate-400">
            Senko attacks the systems you point it at, with real tools. Unauthorized testing is a crime in most countries. Before the first run, read and accept
            these terms.
          </p>
        </div>
        <Points />
        <FullTextLink className="text-sm" />
        <label className="flex cursor-pointer items-start gap-3 rounded-lg border border-line-strong bg-ink/60 p-3 text-sm text-slate-200 hover:border-bolt/50">
          <input type="checkbox" className="mt-0.5 h-4 w-4 shrink-0 accent-[#1fb6ff]" checked={agree} onChange={(e) => setAgree(e.target.checked)} />
          <span>
            I have read and accept the Disclaimer and Acceptable Use Policy. I will test only systems I own or have written permission to test, and I take
            full responsibility for how I use Senko.
          </span>
        </label>
        <ErrorBox message={error} />
        <div className="flex flex-wrap items-center justify-between gap-3">
          <Button onClick={() => void accept()} disabled={!agree || busy}>
            <ShieldCheck className="h-4 w-4" /> {busy ? "Saving…" : "Accept and continue"}
          </Button>
          <span className="text-xs text-slate-500">Policy version {status.version}</span>
        </div>
      </div>
    </div>
  );
}

/** Read-only view of the policy, opened from the side menu. */
export function AupDialog({ onClose }: { onClose: () => void }) {
  const [status, setStatus] = useState<AupStatus | null>(null);
  useEffect(() => {
    api.aup().then(setStatus).catch(() => undefined);
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const when = status?.accepted_at ? new Date(status.accepted_at).toLocaleString() : null;
  return (
    <div className="senko-overlay fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="aup-view-title"
        className="max-h-[90vh] w-full max-w-xl overflow-y-auto rounded-xl border border-line-strong bg-panel shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start gap-3 border-b border-line p-4">
          <Scale className="mt-0.5 h-5 w-5 shrink-0 text-bolt" />
          <div className="min-w-0 flex-1">
            <h3 id="aup-view-title" className="text-sm font-semibold text-white">
              Disclaimer and Acceptable Use Policy
            </h3>
            <p className="mt-1 text-xs text-slate-400">
              {status?.env_managed
                ? "Accepted for this instance by the server setting SENKO_AUP_ACCEPTED."
                : when
                  ? `Accepted on ${when} (version ${status?.version}).`
                  : status
                    ? `Version ${status.version}.`
                    : " "}
            </p>
          </div>
          <button onClick={onClose} className="rounded p-1 text-slate-400 hover:bg-white/5 hover:text-white" aria-label="Close">
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="space-y-4 p-5">
          <Points />
          <FullTextLink className="text-sm" />
        </div>
      </div>
    </div>
  );
}

/** One-line reminder for the sign-in screens and forms. */
export function AupNote({ className }: { className?: string }) {
  return (
    <p className={cx("text-xs leading-relaxed text-slate-500", className)}>
      Authorized security testing only. Use is subject to the{" "}
      <a href={AUP_URL} target="_blank" rel="noreferrer" className="text-slate-400 underline decoration-slate-600 underline-offset-2 hover:text-bolt-bright">
        Acceptable Use Policy
      </a>
      .
    </p>
  );
}
