import { useState } from "react";
import { ChevronDown, ChevronRight, Loader2, ShieldCheck, X } from "lucide-react";
import { api, ApiError, type Board, type BoardFinding } from "./api";
import { SeverityBadge } from "./charts";
import { roleStyle } from "./roles";
import { BUDGET_HELP, formatUsd, parseBudget } from "./TargetForm";
import { Button, StatusPill, cx } from "./ui";

// Grid findings with on-demand Sentinels (v0.9.0a): the operator picks suspected
// (or filed but unchecked) findings and sends a Sentinel to reproduce each one with
// a Safe PoC, also after the mission ended. Verdicts: verified / unverified / false
// positive. Since v0.9.0c a mission run's Sentinel works inside the run itself (Nexus
// spawns it; an ended run is resumed), so no extra run appears; blackboard runs still
// get a Sentinel run of their own, one at a time per target.

export const SENTINEL_ACTIVE = new Set(["queued", "running", "stopping", "pausing", "paused"]);

const VERDICT: Record<string, { label: string; cls: string }> = {
  verified: { label: "Verified", cls: "border-emerald-400/50 bg-emerald-500/10 text-emerald-300" },
  unverified: { label: "Unverified", cls: "border-amber-400/50 bg-amber-500/10 text-amber-300" },
  false_positive: { label: "False positive", cls: "border-slate-500/50 bg-slate-500/10 text-slate-400 line-through" },
};

type SentinelInfo = Pick<BoardFinding, "verify_run" | "verdict" | "verifiable">;

export function sentinelBusy(f: SentinelInfo): boolean {
  return !!f.verify_run && SENTINEL_ACTIVE.has(f.verify_run.status);
}

export function SentinelState({
  finding,
  onVerify,
  busy,
  showVerdict = true,
}: {
  finding: SentinelInfo;
  onVerify: () => void;
  busy: boolean;
  /** The Findings tab shows the verdict with its own badge. */
  showVerdict?: boolean;
}) {
  const sentinel = roleStyle("verifier");
  const run = finding.verify_run;
  if (run && SENTINEL_ACTIVE.has(run.status)) {
    const waiting =
      run.status === "queued"
        ? run.pause_reason === "window"
          ? "waiting for the test window"
          : "in queue"
        : run.status === "paused"
          ? "paused"
          : run.status === "stopping" || run.status === "pausing"
            ? "stopping"
            : "verifying…";
    return (
      <span className={cx("inline-flex shrink-0 items-center gap-1.5 text-xs font-medium", sentinel.text)}>
        {run.status === "running" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <sentinel.icon className="h-3.5 w-3.5" />}
        {sentinel.label} {waiting}
        {run.status === "running" && run.cost_usd != null && <span className="font-normal text-slate-500">{formatUsd(run.cost_usd)}</span>}
      </span>
    );
  }
  const verdict = finding.verdict ? VERDICT[finding.verdict] : null;
  if (!showVerdict && !finding.verifiable) return null;
  return (
    <span className="flex shrink-0 items-center gap-2">
      {verdict && showVerdict && <span className={cx("rounded border px-1.5 py-0.5 text-[11px] font-semibold uppercase", verdict.cls)}>{verdict.label}</span>}
      {finding.verifiable && (
        <button
          type="button"
          disabled={busy}
          onClick={(e) => {
            e.stopPropagation();
            onVerify();
          }}
          className={cx(
            "inline-flex items-center gap-1 rounded-md border px-2 py-0.5 text-xs font-medium transition-colors disabled:opacity-50",
            sentinel.border,
            sentinel.text,
            "hover:bg-teal-400/10"
          )}
          title={`Send a ${sentinel.label} to reproduce this finding with a Safe PoC`}
        >
          <ShieldCheck className="h-3.5 w-3.5" /> {verdict ? "Verify again" : "Verify"}
        </button>
      )}
    </span>
  );
}

export default function GridFindings({ runId, board, onChanged }: { runId: string; board: Board; onChanged: () => void }) {
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [budget, setBudget] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const sentinel = roleStyle("verifier");
  const verifiable = board.findings.filter((f) => f.verifiable);
  const queued = board.findings.filter(sentinelBusy).length;
  const inRun = board.mode === "mission";

  const send = async (ids: string[]) => {
    const usd = budget.trim() ? parseBudget(budget) : undefined;
    if (usd === null) {
      setError(BUDGET_HELP);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      for (const id of ids) await api.verifyFinding(runId, id, usd);
      setPicked(new Set());
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
      onChanged();
    }
  };

  const toggle = (id: string) =>
    setPicked((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <section className="space-y-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <h3 className="text-[15px] font-semibold text-slate-100">Findings</h3>
        <span className="text-xs text-slate-500">
          Pick suspected or unchecked findings and send a <span className={sentinel.text}>{sentinel.label}</span> to reproduce them with a Safe PoC.{" "}
          {inRun
            ? `${roleStyle("main").label} sends them one at a time inside this run, with the same agents; a run that ended is resumed, so no new run is added.`
            : "One runs at a time, with the target's scope, test window and budget."}
        </span>
        {queued > 0 && (
          <span className={cx("text-xs font-medium", sentinel.text)}>
            {queued} {sentinel.label}
            {queued > 1 ? "s" : ""} queued or running
          </span>
        )}
      </div>
      {verifiable.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-line bg-panel/60 px-3 py-2 text-sm">
          <label className="flex items-center gap-2 text-slate-300">
            <input
              type="checkbox"
              className="accent-teal-400"
              checked={picked.size > 0 && picked.size === verifiable.length}
              onChange={(e) => setPicked(e.target.checked ? new Set(verifiable.map((f) => f.id)) : new Set())}
            />
            Select all ({verifiable.length})
          </label>
          <span className="ml-auto text-xs text-slate-500">{inRun ? "Extra run budget if it ended (USD)" : `Budget per ${sentinel.label} (USD)`}</span>
          <input
            className="w-28 rounded-md border border-line bg-ink px-2 py-1 text-sm text-slate-100 placeholder:text-slate-500 focus:border-bolt focus:outline-none"
            placeholder={inRun ? "auto" : "target's"}
            value={budget}
            onChange={(e) => setBudget(e.target.value)}
            aria-label="Budget per Sentinel in USD"
          />
          <Button disabled={busy || picked.size === 0} onClick={() => send([...picked])}>
            {busy ? <Loader2 className="h-4 w-4 animate-spin" /> : <ShieldCheck className="h-4 w-4" />}
            Verify {picked.size || ""} with {sentinel.label}
          </Button>
        </div>
      )}
      {error && <p className="text-sm text-red-300">{error}</p>}
      <div className="overflow-hidden rounded-xl border border-line">
        {board.findings.map((f) => {
          const expanded = open.has(f.id);
          const flip = () =>
            setOpen((prev) => {
              const next = new Set(prev);
              if (next.has(f.id)) next.delete(f.id);
              else next.add(f.id);
              return next;
            });
          const method = f.method && !(f.endpoint ?? "").toUpperCase().startsWith(f.method.toUpperCase()) ? `${f.method} ` : "";
          return (
            <div key={f.id} className="border-b border-line bg-panel last:border-b-0">
              <div
                role="button"
                tabIndex={0}
                onClick={flip}
                onKeyDown={(e) => e.key === "Enter" && flip()}
                className="flex cursor-pointer items-center gap-2 px-3 py-2 text-sm hover:bg-white/[0.03]"
              >
                <input
                  type="checkbox"
                  className={cx("accent-teal-400", !f.verifiable && "invisible")}
                  checked={picked.has(f.id)}
                  disabled={!f.verifiable}
                  onClick={(e) => e.stopPropagation()}
                  onChange={() => toggle(f.id)}
                  aria-label={`Pick ${f.title}`}
                />
                {expanded ? <ChevronDown className="h-3.5 w-3.5 shrink-0 text-slate-500" /> : <ChevronRight className="h-3.5 w-3.5 shrink-0 text-slate-500" />}
                <SeverityBadge severity={f.severity} />
                {(!f.verdict || f.verdict === "unverified") && <StatusPill status={f.status} />}
                <span className={cx("min-w-0 flex-1 truncate", f.verdict === "false_positive" ? "text-slate-500" : "text-slate-100")}>{f.title}</span>
                <span className="hidden max-w-[28%] truncate font-mono text-xs text-slate-500 md:block" title={f.endpoint ?? ""}>
                  {method}
                  {f.endpoint}
                  {f.parameter ? ` [${f.parameter}]` : ""}
                </span>
                <SentinelState finding={f} busy={busy} onVerify={() => send([f.id])} />
              </div>
              {expanded && (
                <div className="space-y-3 border-t border-line/60 bg-black/20 px-9 py-3 text-[13px]">
                  {f.summary && (
                    <div>
                      <p className="mb-1 senko-eyebrow text-slate-400">What the {roleStyle("worker").label} saw</p>
                      <p className="whitespace-pre-wrap text-slate-300">{f.summary}</p>
                    </div>
                  )}
                  {f.verdict && (
                    <div>
                      <p className={cx("mb-1 senko-eyebrow", sentinel.text)}>
                        {sentinel.label} verdict: {VERDICT[f.verdict]?.label ?? f.verdict}
                        {f.verified_at && <span className="ml-2 font-normal normal-case text-slate-500">{new Date(f.verified_at).toLocaleString()}</span>}
                      </p>
                      <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-line bg-panel p-3 font-mono text-xs text-slate-300">
                        {f.verdict_note || "No evidence given."}
                      </pre>
                    </div>
                  )}
                  {f.verify_run?.in_run && (
                    <p className="text-xs text-slate-500">
                      {sentinelBusy(f)
                        ? `${roleStyle("main").label} sent a ${sentinel.label} inside this run; watch it in Live agents or Agent flow.`
                        : `Checked by a ${sentinel.label} inside this run.`}
                    </p>
                  )}
                  {f.verify_run && !f.verify_run.in_run && (
                    <p className="flex flex-wrap items-center gap-2 text-xs text-slate-500">
                      {sentinel.label} run <span className="font-mono">{f.verify_run.id.slice(4)}</span>
                      <StatusPill status={f.verify_run.status} />
                      {f.verify_run.cost_usd != null && (
                        <span>
                          {formatUsd(f.verify_run.cost_usd)}
                          {f.verify_run.budget_usd ? ` / ${formatUsd(f.verify_run.budget_usd)}` : ""}
                        </span>
                      )}
                      <span>· its live log is in the Runs tab</span>
                      {sentinelBusy(f) && (
                        <Button
                          kind="danger"
                          onClick={() =>
                            api
                              .stopRun(f.verify_run!.id)
                              .then(onChanged)
                              .catch((e) => setError(String(e.message ?? e)))
                          }
                        >
                          <X className="h-3.5 w-3.5" /> Stop {sentinel.label}
                        </Button>
                      )}
                    </p>
                  )}
                  {!f.summary && !f.verdict && !f.verify_run && <p className="text-slate-500">No details recorded.</p>}
                </div>
              )}
            </div>
          );
        })}
        {!board.findings.length && <p className="bg-panel px-3 py-2 text-sm text-slate-500">None yet.</p>}
      </div>
    </section>
  );
}
