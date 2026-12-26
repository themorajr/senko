import { useEffect, useMemo, useState } from "react";
import { Scale } from "lucide-react";
import { api, type CompareRow, type Coverage, type CoverageOutcome, type Run, type RunMode, type WstgCoverage, type WstgState } from "./api";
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
          <p className="senko-eyebrow text-bolt">Coverage</p>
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

      <WstgPanel runId={shown} refresh={cov?.total ?? 0} />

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
        <div className="overflow-x-auto rounded-xl border border-line">
          <table className="w-full text-left text-sm">
            <thead className="bg-white/[0.03] senko-eyebrow text-slate-500">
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
  const total = Math.round(seconds / 60); // round first, so 3599 s is "1h 0m" and never "60m"
  const h = Math.floor(total / 60);
  const m = total % 60;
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
  { key: "with_evidence", label: "With proof", better: "high", show: (r) => String(r.with_evidence ?? 0), hint: "findings with saved request/response evidence" },
  { key: "cost_per_finding", label: "$/finding", better: "low", show: (r) => (r.cost_per_finding == null ? "-" : formatUsd(r.cost_per_finding)), hint: "LLM spend per real finding (not false positives)" },
  { key: "agents", label: "Agents", better: "low", show: (r) => String(r.agents ?? 0), hint: "agents the run started (Nexus, Cortex, Strikers, Sentinels)" },
  { key: "tool_calls", label: "Tool calls", better: "low", show: (r) => `${r.tool_calls ?? 0}${r.tool_errors ? ` (${r.tool_errors} failed)` : ""}`, hint: "tool calls, and how many returned an error" },
  { key: "loops_stopped", label: "Loops", better: "low", show: (r) => String(r.loops_stopped ?? 0), hint: "Strikers the loop guard stopped (Mission pool)" },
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
    // A changed-files run does less work, so it does not compete with full runs.
    const full = shown.filter((r) => r.source_scope !== "changed");
    if (full.length < 2) return out;
    for (const c of COLS) {
      const values = full.map((r) => r[c.key]).filter((v): v is number => typeof v === "number");
      if (values.length >= 2) out[c.key] = c.better === "low" ? Math.min(...values) : Math.max(...values);
    }
    return out;
  }, [shown]);
  const modes = (["mission", "strix"] as RunMode[]).filter((m) => shown.some((r) => r.mode === m && r.source_scope !== "changed"));

  if (!rows?.length) return null;
  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-center gap-3">
        <p className="inline-flex items-center gap-1.5 senko-eyebrow text-bolt">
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
            <thead className="senko-eyebrow text-slate-500">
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
                  <td className="px-2 py-1.5 text-xs text-slate-300">
                    {MODE_NAMES[r.mode] ?? r.mode}
                    {r.source_scope === "changed" && <span className="text-slate-500"> · changed files</span>}
                  </td>
                  {COLS.map((c) => (
                    <td
                      key={c.key}
                      className={cx(
                        "px-2 py-1.5 text-right font-mono text-xs",
                        r.source_scope !== "changed" && best[c.key] != null && r[c.key] === best[c.key] ? "font-semibold text-emerald-300" : "text-slate-200"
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
                  const group = shown.filter((r) => r.mode === m && r.source_scope !== "changed");
                  return (
                    <tr key={`avg-${m}`} className="border-t border-line bg-white/[0.02] text-xs text-slate-400">
                      <td className="px-2 py-1.5" colSpan={2}>
                        Average {MODE_NAMES[m]} ({group.length})
                      </td>
                      {COLS.map((c) => {
                        const v = average(group, c.key);
                        const text =
                          v == null ? "-" : c.key === "duration_s" ? duration(v) : c.key === "cost_usd" || c.key === "cost_per_finding" ? formatUsd(v) : v.toFixed(1);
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

const WSTG_STYLE: Record<WstgState, string> = {
  finding: "border-rose-400/60 bg-rose-500/15 text-rose-200",
  reviewed: "border-emerald-400/50 bg-emerald-500/10 text-emerald-200",
  not_seen: "border-line text-slate-500",
};

/** v0.9.0i: the run's work placed on the OWASP WSTG checklist, plus its findings' CWEs. */
function WstgPanel({ runId, refresh }: { runId: string; refresh: number }) {
  const [data, setData] = useState<WstgCoverage | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  useEffect(() => {
    api
      .runWstg(runId)
      .then(setData)
      .catch(() => setData(null));
  }, [runId, refresh]);
  if (!data) return null;
  const t = data.totals;
  return (
    <Card className="space-y-3">
      <div className="flex flex-wrap items-baseline gap-3">
        <p className="senko-eyebrow text-bolt">OWASP WSTG</p>
        <span className="text-sm text-slate-300">
          <b className="text-white">{t.finding + t.reviewed}</b> of {t.finding + t.reviewed + t.not_seen} tests touched
        </span>
        <span className="text-xs text-rose-200">{t.finding} with findings</span>
        <span className="text-xs text-emerald-200">{t.reviewed} reviewed</span>
        <span className="text-xs text-slate-500">Matched from the coverage ledger and findings by keywords: a guide to gaps, not a certification.</span>
      </div>
      <div className="grid gap-2 md:grid-cols-2">
        {data.categories.map((c) => (
          <div key={c.id} className="rounded-lg border border-line bg-black/20">
            <button className="flex w-full items-center gap-2 px-3 py-2 text-left text-sm" onClick={() => setOpen(open === c.id ? null : c.id)}>
              <span className="min-w-0 flex-1 truncate text-slate-200">{c.name}</span>
              <span className="font-mono text-xs text-slate-400">
                {c.touched}/{c.tests.length}
              </span>
              <span className="h-1.5 w-20 overflow-hidden rounded-full bg-white/5">
                <span className="block h-full bg-bolt" style={{ width: `${(c.touched / Math.max(1, c.tests.length)) * 100}%` }} />
              </span>
            </button>
            {open === c.id && (
              <div className="flex flex-wrap gap-1.5 border-t border-line px-3 py-2">
                {c.tests.map((test) => (
                  <a
                    key={test.id}
                    href={test.reference}
                    target="_blank"
                    rel="noreferrer noopener"
                    title={`${test.name}${test.findings.length ? `\nFindings: ${test.findings.join("; ")}` : ""}`}
                    className={cx("rounded border px-1.5 py-0.5 font-mono text-[11px]", WSTG_STYLE[test.state])}
                  >
                    {test.id.replace("WSTG-", "")}
                  </a>
                ))}
              </div>
            )}
          </div>
        ))}
      </div>
      {data.cwe.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <span className="text-slate-500">CWE of findings:</span>
          {data.cwe.map((c) => (
            <a key={c.id} href={c.url} target="_blank" rel="noreferrer noopener" className="rounded border border-line px-1.5 py-0.5 font-mono text-slate-300 hover:text-white">
              {c.id}
              {c.count > 1 ? ` ×${c.count}` : ""}
            </a>
          ))}
        </div>
      )}
      <p className="text-[11px] text-slate-600">
        Test list from the{" "}
        <a className="underline" href={data.source.url} target="_blank" rel="noreferrer noopener">
          OWASP Web Security Testing Guide
        </a>{" "}
        (© OWASP Foundation, {data.source.license}). CWE is a trademark of The MITRE Corporation.
      </p>
    </Card>
  );
}
