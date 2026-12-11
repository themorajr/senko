import { useEffect, useMemo, useState } from "react";
import { Scale } from "lucide-react";
import { api, type CompareRow, type Coverage, type CoverageOutcome, type Run, type RunMode } from "./api";
import { SeverityChips } from "./charts";
import { formatUsd } from "./TargetForm";
import { roleStyle } from "./roles";
import { Card, StatusPill, cx, inputClass } from "./ui";

// STEP 7D: what the team tested and what is still open (Strix's coverage
// ledger: each agent records a surface, the risk it tested and how it closed),
// and finished runs side by side for the Mission vs Classic benchmark.

export const OUTCOME_STYLE: Record<CoverageOutcome, { label: string; color: string; hint: string }> = {
  reported: { label: "Finding reported", color: "#ff4d6d", hint: "tested, and a finding was filed" },
  no_issue_found: { label: "No issue found", color: "#34d399", hint: "tested, nothing found" },
  ruled_out: { label: "Ruled out", color: "#1fb6ff", hint: "a control makes the risk impossible here" },
  not_applicable: { label: "Not applicable", color: "#64748b", hint: "the risk does not apply to this surface" },
  needs_follow_up: { label: "Still open", color: "#f5c542", hint: "started but not finished: more work needed" },
};
const ORDER: CoverageOutcome[] = ["reported", "no_issue_found", "ruled_out", "not_applicable", "needs_follow_up"];
const ACTIVE = new Set(["queued", "running", "stopping", "pausing", "paused"]);

export function CoverageBar({ coverage, compact = false }: { coverage: Pick<Coverage, "outcomes" | "total">; compact?: boolean }) {
  if (!coverage.total) return <div className={cx("rounded-full bg-white/5", compact ? "h-1.5" : "h-3")} />;
  return (
    <div className={cx("flex overflow-hidden rounded-full bg-white/5", compact ? "h-1.5" : "h-3")}>
      {ORDER.map((o) => {
        const n = coverage.outcomes[o] ?? 0;
        if (!n) return null;
        return (
          <span
            key={o}
            style={{ width: `${(n / coverage.total) * 100}%`, background: OUTCOME_STYLE[o].color }}
            title={`${OUTCOME_STYLE[o].label}: ${n}`}
          />
        );
      })}
    </div>
  );
}

export default function CoveragePanel({ runs, runId, onPickRun }: { runs: Run[]; runId?: string; onPickRun: (id: string) => void }) {
  const started = runs.filter((r) => r.started_at);
  const shown = runId ?? started[0]?.id;
  const run = runs.find((r) => r.id === shown);
  const [cov, setCov] = useState<Coverage | null>(null);
  const [filter, setFilter] = useState<CoverageOutcome | "all">("all");
  const live = !!run && ACTIVE.has(run.status);

  useEffect(() => {
    if (!shown) return;
    setCov(null);
    let stop = false;
    const load = () =>
      api
        .runCoverage(shown)
        .then((c) => !stop && setCov(c))
        .catch(() => undefined);
    void load();
    if (!live) return () => void (stop = true);
    const timer = setInterval(load, 4000);
    return () => {
      stop = true;
      clearInterval(timer);
    };
  }, [shown, live]);

  if (!shown) return <Card className="text-sm text-slate-500">No run has started yet. Coverage appears here once agents start recording what they test.</Card>;
  const entries = (cov?.entries ?? []).filter((e) => filter === "all" || e.outcome === filter);
  const pct = cov?.total ? Math.round((cov.closed / cov.total) * 100) : 0;

  return (
    <div className="space-y-4">
      <Card className="space-y-3">
        <div className="flex flex-wrap items-center gap-3">
          <p className="text-xs font-semibold uppercase tracking-wide text-bolt">Coverage</p>
          <select className={inputClass + " !w-auto !py-1 text-xs"} value={shown} onChange={(e) => onPickRun(e.target.value)} aria-label="Run">
            {started.map((r) => (
              <option key={r.id} value={r.id}>
                {r.run_name ?? r.id} · {r.mode ?? "strix"} · {r.status}
              </option>
            ))}
          </select>
          {run && <StatusPill status={run.status} />}
          {cov && !cov.final && live && <span className="text-xs text-slate-500">live ledger, updates as agents record coverage</span>}
        </div>
        {cov && (
          <>
            <div className="flex flex-wrap items-baseline gap-x-6 gap-y-1">
              <p className="text-2xl font-semibold text-white">
                {cov.closed}
                <span className="text-base font-normal text-slate-400"> of {cov.total} surfaces closed</span>
              </p>
              <p className={cx("text-sm", cov.open ? "text-amber-200" : "text-slate-400")}>{cov.open} still open</p>
              <p className="text-sm text-slate-400">{cov.risk_areas} risk areas</p>
              {cov.total > 0 && <p className="text-sm text-slate-500">{pct}% closed</p>}
            </div>
            <CoverageBar coverage={cov} />
            <div className="flex flex-wrap gap-2 text-xs">
              <button
                onClick={() => setFilter("all")}
                className={cx("rounded border px-2 py-0.5", filter === "all" ? "border-bolt text-white" : "border-line text-slate-400")}
              >
                All {cov.total}
              </button>
              {ORDER.map((o) => (
                <button
                  key={o}
                  onClick={() => setFilter(o)}
                  title={OUTCOME_STYLE[o].hint}
                  className={cx(
                    "inline-flex items-center gap-1.5 rounded border px-2 py-0.5",
                    filter === o ? "border-bolt text-white" : "border-line text-slate-400"
                  )}
                >
                  <span className="h-2 w-2 rounded-sm" style={{ background: OUTCOME_STYLE[o].color }} />
                  {OUTCOME_STYLE[o].label} {cov.outcomes[o] ?? 0}
                </button>
              ))}
            </div>
            {cov.final && cov.complete === false && !!cov.caveats?.length && (
              <ul className="list-disc space-y-0.5 pl-5 text-xs text-amber-200/80">
                {cov.caveats.map((c) => (
                  <li key={c}>{c}</li>
                ))}
              </ul>
            )}
          </>
        )}
      </Card>

      {cov && !cov.total && (
        <Card className="text-sm text-slate-500">
          {live
            ? "No coverage recorded yet. Agents record each surface they test as they go."
            : run?.mode === "mission"
              ? "This run recorded no coverage. Mission runs before v0.7.8 did not ask the team to record it; the endpoints it mapped are on the Assets tab."
              : "This run recorded no coverage."}
        </Card>
      )}
      {entries.length > 0 && (
        <div className="overflow-hidden rounded-xl border border-line">
          <table className="w-full text-left text-sm">
            <thead className="bg-white/[0.03] text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-3 py-2">Surface</th>
                <th className="px-3 py-2">Tested for</th>
                <th className="px-3 py-2">Result</th>
                <th className="hidden px-3 py-2 lg:table-cell">Why</th>
                <th className="px-3 py-2">By</th>
              </tr>
            </thead>
            <tbody>
              {entries.map((e) => {
                const style = OUTCOME_STYLE[e.outcome as CoverageOutcome];
                return (
                  <tr key={`${e.surface}|${e.risk_area}`} className="border-t border-line bg-panel align-top">
                    <td className="max-w-[260px] break-all px-3 py-2 font-mono text-xs text-slate-200">{e.surface}</td>
                    <td className="px-3 py-2 text-slate-300">{e.risk_area}</td>
                    <td className="whitespace-nowrap px-3 py-2">
                      <span className="inline-flex items-center gap-1.5 text-xs" style={{ color: style?.color }}>
                        <span className="h-2 w-2 rounded-sm" style={{ background: style?.color }} />
                        {style?.label ?? e.outcome}
                      </span>
                    </td>
                    <td className="hidden max-w-[360px] px-3 py-2 text-xs text-slate-400 lg:table-cell">{e.evidence}</td>
                    <td className="whitespace-nowrap px-3 py-2 text-xs text-slate-500">{e.by}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// -- run comparison (the testfire benchmark) -----------------------------------

function duration(seconds: number | null): string {
  if (seconds == null) return "-";
  const h = Math.floor(seconds / 3600);
  const m = Math.round((seconds % 3600) / 60);
  return h ? `${h}h ${m}m` : `${m}m`;
}

type Col = { key: keyof CompareRow; label: string; better: "low" | "high"; show: (r: CompareRow) => string; hint: string };

const COLS: Col[] = [
  { key: "duration_s", label: "Duration", better: "low", show: (r) => duration(r.duration_s), hint: "start to end" },
  { key: "cost_usd", label: "Cost", better: "low", show: (r) => formatUsd(r.cost_usd), hint: "LLM spend reported by the engine" },
  { key: "findings", label: "Findings", better: "high", show: (r) => String(r.findings), hint: `filed findings, without ${roleStyle("verifier").label}'s false positives` },
  { key: "verified", label: "Verified", better: "high", show: (r) => String(r.verified), hint: `findings ${roleStyle("verifier").label} reproduced (Mission only)` },
  { key: "surfaces", label: "Surfaces", better: "high", show: (r) => String(r.surfaces), hint: "surfaces in the coverage ledger" },
  { key: "endpoints", label: "Endpoints", better: "high", show: (r) => String(r.endpoints), hint: "distinct in-scope endpoint paths the run found: coverage rows, findings and (Mission) endpoints mapped on the Grid" },
  { key: "still_open", label: "Still open", better: "low", show: (r) => (r.still_open == null ? "-" : String(r.still_open)), hint: "coverage rows left for follow-up (- = no coverage recorded)" },
];

const MODE_NAMES: Record<RunMode, string> = { mission: "Mission", strix: "Classic", blackboard: "Blackboard" };

function average(rows: CompareRow[], key: keyof CompareRow): number | null {
  const values = rows.map((r) => r[key]).filter((v): v is number => typeof v === "number");
  return values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
}

export function ComparePanel({ targetId, refreshKey }: { targetId: string; refreshKey: number }) {
  const [rows, setRows] = useState<CompareRow[] | null>(null);
  const [onlyCompleted, setOnlyCompleted] = useState(true);
  useEffect(() => {
    api
      .compareRuns(targetId)
      .then((d) => setRows(d.runs))
      .catch(() => setRows([]));
  }, [targetId, refreshKey]);

  const shown = useMemo(() => (rows ?? []).filter((r) => !onlyCompleted || r.status === "completed"), [rows, onlyCompleted]);
  const best = useMemo(() => {
    const out: Partial<Record<keyof CompareRow, number>> = {};
    if (shown.length < 2) return out;
    for (const c of COLS) {
      const values = shown.map((r) => r[c.key]).filter((v): v is number => typeof v === "number");
      if (values.length >= 2) out[c.key] = c.better === "low" ? Math.min(...values) : Math.max(...values);
    }
    return out;
  }, [shown]);
  const modes = (["mission", "strix"] as RunMode[]).filter((m) => shown.some((r) => r.mode === m));

  if (!rows?.length) return null;
  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <p className="inline-flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-bolt">
          <Scale className="h-4 w-4" /> Compare runs
        </p>
        <span className="text-xs text-slate-500">Finished runs side by side, e.g. a Mission and a Classic run on the same target. Best value in each column is highlighted.</span>
        <label className="ml-auto inline-flex items-center gap-1.5 text-xs text-slate-400">
          <input type="checkbox" checked={onlyCompleted} onChange={(e) => setOnlyCompleted(e.target.checked)} /> Completed only
        </label>
      </div>
      {!shown.length ? (
        <p className="text-sm text-slate-500">No completed runs yet.</p>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-2 py-1.5">Run</th>
                <th className="px-2 py-1.5">Mode</th>
                {COLS.map((c) => (
                  <th key={c.key} className="px-2 py-1.5 text-right" title={c.hint}>
                    {c.label}
                  </th>
                ))}
                <th className="px-2 py-1.5">Severity</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((r) => (
                <tr key={r.id} className="border-t border-line">
                  <td className="px-2 py-1.5 font-mono text-xs text-slate-400" title={`${r.model} · ${r.max_turns} turns`}>
                    {r.id.slice(4, 12)}
                    {r.status !== "completed" && <span className="ml-1 text-slate-500">({r.status})</span>}
                  </td>
                  <td className="px-2 py-1.5 text-xs text-slate-300">{MODE_NAMES[r.mode] ?? r.mode}</td>
                  {COLS.map((c) => (
                    <td
                      key={c.key}
                      className={cx(
                        "px-2 py-1.5 text-right font-mono text-xs",
                        best[c.key] != null && r[c.key] === best[c.key] ? "font-semibold text-emerald-300" : "text-slate-200"
                      )}
                    >
                      {c.show(r)}
                    </td>
                  ))}
                  <td className="px-2 py-1.5">
                    <SeverityChips counts={r.severity} />
                  </td>
                </tr>
              ))}
              {modes.length > 1 &&
                modes.map((m) => {
                  const group = shown.filter((r) => r.mode === m);
                  return (
                    <tr key={`avg-${m}`} className="border-t border-line bg-white/[0.02] text-xs text-slate-400">
                      <td className="px-2 py-1.5" colSpan={2}>
                        Average {MODE_NAMES[m]} ({group.length})
                      </td>
                      {COLS.map((c) => {
                        const v = average(group, c.key);
                        const text =
                          v == null ? "-" : c.key === "duration_s" ? duration(v) : c.key === "cost_usd" ? formatUsd(v) : v.toFixed(1);
                        return (
                          <td key={c.key} className="px-2 py-1.5 text-right font-mono">
                            {text}
                          </td>
                        );
                      })}
                      <td />
                    </tr>
                  );
                })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
