import { useState } from "react";
import { RotateCcw } from "lucide-react";
import { api, ApiError, FINDING_STATUSES, type Finding, type FindingStatus } from "./api";
import { Button, ErrorBox, cx, inputClass } from "./ui";

const STYLES: Record<FindingStatus, string> = {
  open: "border-bolt/40 text-bolt-bright",
  retest: "border-violet-400/50 text-violet-200",
  fixed: "border-emerald-400/50 text-emerald-200",
  accepted_risk: "border-amber-400/50 text-amber-200",
  false_positive: "border-slate-500/50 text-slate-400",
};

export function statusLabel(status?: FindingStatus): string {
  return FINDING_STATUSES.find((s) => s.id === (status ?? "open"))?.label ?? String(status);
}

export const CLOSED_STATUSES = new Set<FindingStatus>(["fixed", "accepted_risk", "false_positive"]);

/** The operator's status of a finding (STEP 8), with the result of a retest when there is one. */
export function StatusBadge({ finding }: { finding: Finding }) {
  const status = finding.status ?? "open";
  return (
    <span className="inline-flex shrink-0 items-center gap-1">
      <span className={cx("rounded border px-1.5 py-0.5 text-[11px] font-medium", STYLES[status])} title={finding.status_note || undefined}>
        {statusLabel(status)}
      </span>
      {status === "retest" && finding.retest_result && (
        <span
          className={cx(
            "inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 text-[11px]",
            finding.retest_result === "not_reproduced" ? "bg-emerald-500/15 text-emerald-200" : "bg-red-500/15 text-red-200"
          )}
          title="Result of the first run that finished after you marked it Retest"
        >
          <RotateCcw className="h-3 w-3" />
          {finding.retest_result === "not_reproduced" ? "not found again" : "still found"}
        </span>
      )}
    </span>
  );
}

/** Status picker + note, saved per target (the same finding in later runs keeps it). */
export function StatusEditor({ targetId, finding, onSaved }: { targetId: string; finding: Finding; onSaved: (f: Finding) => void }) {
  const [status, setStatus] = useState<FindingStatus>(finding.status ?? "open");
  const [note, setNote] = useState(finding.status_note ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  if (!finding.fkey) return null;
  const dirty = status !== (finding.status ?? "open") || note !== (finding.status_note ?? "");

  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      const r = await api.setFindingStatus(targetId, finding.fkey!, status, note);
      onSaved({ ...finding, status: r.status, status_note: r.note, status_at: r.updated_at });
      setSaved(true);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="mt-5 space-y-2 rounded-lg border border-line bg-panel p-3">
      <h3 className="text-xs font-semibold uppercase tracking-wide text-bolt">Status</h3>
      <div className="flex flex-wrap gap-1.5">
        {FINDING_STATUSES.map((s) => (
          <button
            key={s.id}
            onClick={() => {
              setStatus(s.id);
              setSaved(false);
            }}
            className={cx(
              "rounded-md border px-2.5 py-1 text-xs",
              status === s.id ? STYLES[s.id] + " bg-white/5" : "border-line text-slate-400 hover:text-white"
            )}
          >
            {s.label}
          </button>
        ))}
      </div>
      <textarea
        className={inputClass + " min-h-[60px]"}
        placeholder="Note (e.g. fixed in release 2.3, ticket SEC-42)"
        value={note}
        maxLength={2000}
        onChange={(e) => {
          setNote(e.target.value);
          setSaved(false);
        }}
      />
      <p className="text-xs text-slate-500">
        Kept for this target: the same finding in later runs keeps its status. Fixed, Accepted risk and False positive no longer count in the posture.
        Mark <b className="text-slate-300">Retest</b> and start a run: Senko shows whether the run found it again. Or press{" "}
        <b className="text-slate-300">Retest now</b>: a Sentinel replays the saved proof and its variants, then sets the status itself
        (still there = Open, gone = Fixed, can't tell = stays Retest) and keeps its requests as new evidence.
      </p>
      <ErrorBox message={error} />
      <div className="flex items-center gap-2">
        <Button onClick={save} disabled={busy || !dirty}>
          {busy ? "Saving…" : "Save status"}
        </Button>
        <Button
          kind="ghost"
          disabled={busy}
          onClick={async () => {
            setBusy(true);
            setError(null);
            try {
              const run = await api.retestFinding(targetId, finding.fkey!);
              const queued = `Retest run ${run.id} queued by the operator.`;
              setStatus("retest");
              setNote(queued);
              onSaved({ ...finding, status: "retest", status_note: queued, status_at: new Date().toISOString() });
              setSaved(true);
            } catch (e) {
              setError(e instanceof ApiError ? e.message : String(e));
            } finally {
              setBusy(false);
            }
          }}
        >
          Retest now
        </Button>
        {saved && !dirty && <span className="text-xs text-bolt-bright">Saved</span>}
      </div>
    </section>
  );
}
