import { useEffect, useState } from "react";
import { AlertTriangle, Loader2, Trash2, X } from "lucide-react";
import { api, ApiError, type Run } from "./api";
import { Button, cx } from "./ui";

// Delete a run (v0.9.0b). Permanent, so it takes three human steps: type the run's
// name, solve a small sum from the server, then click Delete twice (the second
// click confirms). Cancel closes without deleting.

type Challenge = { challenge: string; question: string; confirm_name: string };

const field =
  "w-full rounded-md border border-line bg-ink px-3 py-2 font-mono text-sm text-slate-100 placeholder:text-slate-600 focus:border-red-400 focus:outline-none";

export default function DeleteRunDialog({ run, onClose, onDeleted }: { run: Run; onClose: () => void; onDeleted: () => void }) {
  const [check, setCheck] = useState<Challenge | null>(null);
  const [name, setName] = useState("");
  const [answer, setAnswer] = useState("");
  const [armed, setArmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fresh = () => {
    setArmed(false);
    setAnswer("");
    api
      .runDeleteChallenge(run.id)
      .then(setCheck)
      .catch((e) => setError(e instanceof ApiError ? e.message : String(e)));
  };
  useEffect(fresh, [run.id]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const nameOk = !!check && name.trim() === check.confirm_name;
  const answerOk = answer.trim() !== "";
  const ready = nameOk && answerOk && !busy;

  const submit = async () => {
    if (!check || !ready) return;
    if (!armed) {
      setArmed(true);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.deleteRun(run.id, { confirm_name: name.trim(), challenge: check.challenge, answer: answer.trim() });
      onDeleted();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
      fresh(); // a used or wrong check is gone on the server: ask a new sum
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="senko-overlay fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4" onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby="delete-run-title"
        className="w-full max-w-md rounded-xl border border-red-500/40 bg-panel shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start gap-3 border-b border-line p-4">
          <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-red-400" />
          <div className="min-w-0 flex-1">
            <h3 id="delete-run-title" className="text-sm font-semibold text-white">
              Delete this run permanently?
            </h3>
            <p className="mt-1 text-xs text-slate-400">
              Its findings, Grid (facts, Relays, logs), agent flow, traffic and files are deleted for good
              {run.mode !== "verify" ? ", with the Sentinel runs that checked its findings" : ""}. This cannot be undone.
            </p>
          </div>
          <button onClick={onClose} className="rounded p-1 text-slate-400 hover:bg-white/5 hover:text-white" aria-label="Cancel">
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="space-y-4 p-4 text-sm">
          <label className="block space-y-1.5">
            <span className="text-slate-300">
              1. Type the run name <b className="select-all font-mono text-white">{check?.confirm_name ?? "…"}</b>
            </span>
            <input
              className={cx(field, name && !nameOk && "border-red-500/60")}
              value={name}
              onChange={(e) => {
                setName(e.target.value);
                setArmed(false);
              }}
              autoFocus
              autoComplete="off"
              spellCheck={false}
            />
          </label>
          <label className="block space-y-1.5">
            <span className="text-slate-300">
              2. Prove you are human: <b className="font-mono text-white">{check?.question ?? "…"} = ?</b>
            </span>
            <input
              className={field}
              inputMode="numeric"
              value={answer}
              onChange={(e) => {
                setAnswer(e.target.value.replace(/[^0-9]/g, ""));
                setArmed(false);
              }}
              onKeyDown={(e) => e.key === "Enter" && void submit()}
              autoComplete="off"
            />
          </label>
          <p className="text-xs text-slate-500">3. Press Delete, then press it again to confirm.</p>
          {error && <p className="text-sm text-red-300">{error}</p>}
        </div>
        <div className="flex justify-end gap-2 border-t border-line p-3">
          <Button kind="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button kind="danger" disabled={!ready} onClick={() => void submit()}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <Trash2 className="h-4 w-4" />}
            {armed ? "Click again to delete for good" : "Delete run"}
          </Button>
        </div>
      </div>
    </div>
  );
}
