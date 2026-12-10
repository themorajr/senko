import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, Play, Square, Trash2, Workflow, X } from "lucide-react";
import { api, ApiError, SEVERITIES, type Finding, type Target } from "./api";
import { SeverityBadge, SeverityChips } from "./charts";
import { Button, Card, ErrorBox, StatusPill, cx } from "./ui";

const ACTIVE = new Set(["queued", "running", "stopping"]);

export default function TargetPage({
  targetId,
  autoStart,
  onBack,
}: {
  targetId: string;
  autoStart: boolean;
  onBack: (tenantId: string | null) => void;
}) {
  const [target, setTarget] = useState<Target | null>(null);
  const [findings, setFindings] = useState<{ run_id: string | null; run_status?: string; findings: Finding[] } | null>(null);
  const [runId, setRunId] = useState<string | undefined>(undefined);
  const [open, setOpen] = useState<Finding | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [started, setStarted] = useState(false);

  const load = useCallback(() => {
    api.target(targetId).then(setTarget).catch((e) => setError(String(e.message ?? e)));
    api.targetFindings(targetId, runId).then(setFindings).catch(() => undefined);
  }, [targetId, runId]);

  const start = useCallback(async () => {
    setBusy(true);
    setError(null);
    try {
      await api.startRun(targetId);
      setRunId(undefined);
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }, [targetId, load]);

  useEffect(() => {
    load();
    const timer = setInterval(load, 3000);
    return () => clearInterval(timer);
  }, [load]);

  useEffect(() => {
    if (autoStart && !started) {
      setStarted(true);
      void start();
    }
  }, [autoStart, started, start]);

  if (!target) return <ErrorBox message={error} />;
  const running = target.active;
  const sorted = [...(findings?.findings ?? [])].sort(
    (a, b) => SEVERITIES.indexOf(a.severity) - SEVERITIES.indexOf(b.severity) || (b.cvss ?? 0) - (a.cvss ?? 0)
  );

  return (
    <div className="space-y-6">
      <button onClick={() => onBack(target.tenant_id)} className="inline-flex items-center gap-1 text-sm text-slate-400 hover:text-white">
        <ArrowLeft className="h-4 w-4" /> {target.tenant_name ?? "Tenant"} · Targets
      </button>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0">
          <h1 className="truncate text-2xl font-semibold text-white">{target.name}</h1>
          <p className="mt-1 text-sm text-slate-400">
            Guard: {target.guard_template} · Level: {target.run_level} · Model: {target.model}
            {target.bulk && " · Bulk"}
          </p>
        </div>
        <div className="flex gap-2">
          <Button
            kind="danger"
            disabled={running || busy}
            onClick={async () => {
              if (!window.confirm(`Delete ${target.name} and its run history?`)) return;
              await api.deleteTarget(target.id).catch((e) => setError(String(e.message ?? e)));
              onBack(target.tenant_id);
            }}
          >
            <Trash2 className="h-4 w-4" /> Delete
          </Button>
          <Button onClick={start} disabled={busy || running}>
            <Play className="h-4 w-4" /> Start run
          </Button>
        </div>
      </div>
      <ErrorBox message={error} />

      <div className="grid gap-3 md:grid-cols-3">
        <Card>
          <p className="text-xs font-semibold uppercase tracking-wide text-bolt">{target.bulk ? "Targets" : "Target"}</p>
          <ul className="mt-2 space-y-1 break-all font-mono text-sm text-slate-200">
            {target.scope.map((s) => (
              <li key={s}>{s}</li>
            ))}
          </ul>
        </Card>
        <Card>
          <p className="text-xs font-semibold uppercase tracking-wide text-red-300">Exclude</p>
          <ul className="mt-2 space-y-1 break-all font-mono text-sm text-slate-200">
            {target.exclude.length ? target.exclude.map((s) => <li key={s}>{s}</li>) : <li className="text-slate-500">Nothing excluded</li>}
          </ul>
        </Card>
        <Card>
          <p className="text-xs font-semibold uppercase tracking-wide text-slate-400">Posture</p>
          <p className="mt-2 text-2xl font-semibold text-white">{target.finding_count}</p>
          <p className="mb-2 text-xs text-slate-500">open findings · {target.run_count} runs</p>
          <SeverityChips counts={target.severity} />
        </Card>
      </div>
      {target.goal && (
        <Card>
          <p className="text-xs font-semibold uppercase tracking-wide text-bolt">Goal</p>
          <p className="mt-2 text-sm text-slate-200">{target.goal}</p>
        </Card>
      )}

      <section className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-lg font-semibold text-white">Findings</h2>
          {findings?.run_id && (
            <span className="text-xs text-slate-500">
              from run {findings.run_id.slice(4)} {findings.run_status && `(${findings.run_status})`}
              {runId && (
                <button className="ml-2 text-bolt hover:underline" onClick={() => setRunId(undefined)}>
                  show latest
                </button>
              )}
            </span>
          )}
        </div>
        {!sorted.length && (
          <Card className="text-sm text-slate-500">{running ? "The run is in progress. Findings appear here as agents report them." : "No findings."}</Card>
        )}
        {sorted.length > 0 && (
          <div className="overflow-hidden rounded-xl border border-line">
            {sorted.map((f) => (
              <button
                key={f.id}
                onClick={() => setOpen(f)}
                className="flex w-full items-center gap-3 border-b border-line bg-panel px-4 py-3 text-left last:border-b-0 hover:bg-white/[0.03]"
              >
                <SeverityBadge severity={f.severity} />
                <span className="min-w-0 flex-1 truncate text-sm text-slate-100">{f.title}</span>
                {f.endpoint && <span className="hidden max-w-[30%] truncate font-mono text-xs text-slate-500 md:block">{f.method ? `${f.method} ` : ""}{f.endpoint}</span>}
                {f.cvss != null && <span className="font-mono text-xs text-slate-400">CVSS {f.cvss}</span>}
              </button>
            ))}
          </div>
        )}
      </section>

      <section className="space-y-2">
        <h2 className="text-lg font-semibold text-white">Agent flow</h2>
        <Card className="flex items-center gap-3 text-sm text-slate-500">
          <Workflow className="h-5 w-5 text-bolt" />
          The graph of which agent did what, and who picked up the work next, arrives with the live view in STEP 5.
        </Card>
      </section>

      <section className="space-y-2">
        <h2 className="text-lg font-semibold text-white">Runs</h2>
        {!target.runs?.length && <p className="text-sm text-slate-500">No runs yet.</p>}
        {target.runs?.map((r) => (
          <div
            key={r.id}
            className={cx("rounded-lg border bg-panel px-4 py-3", findings?.run_id === r.id ? "border-bolt/50" : "border-line")}
          >
            <div className="flex flex-wrap items-center gap-3">
              <StatusPill status={r.status} />
              <span className="font-mono text-xs text-slate-400">{r.run_name ?? r.id}</span>
              <span className="text-xs text-slate-500">
                {r.max_turns} turns · {r.model} · {r.finding_count ?? 0} findings
              </span>
              <span className="ml-auto text-xs text-slate-500">{new Date(r.created_at).toLocaleString()}</span>
              {findings?.run_id !== r.id && (r.finding_count ?? 0) > 0 && (
                <Button kind="ghost" onClick={() => setRunId(r.id)}>
                  View findings
                </Button>
              )}
              {ACTIVE.has(r.status) && r.status !== "stopping" && (
                <Button kind="danger" onClick={() => api.stopRun(r.id).then(load).catch((e) => setError(String(e.message ?? e)))}>
                  <Square className="h-3.5 w-3.5" /> Stop
                </Button>
              )}
            </div>
            {r.status === "failed" && r.error && (
              <pre className="mt-3 max-h-48 overflow-auto whitespace-pre-wrap rounded-md bg-black/60 p-3 font-mono text-xs text-red-300">{r.error}</pre>
            )}
          </div>
        ))}
      </section>

      {open && findings?.run_id && <FindingDrawer runId={findings.run_id} finding={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

const SECTIONS: [string, string][] = [
  ["description", "Description"],
  ["impact", "Impact"],
  ["technical_analysis", "Technical analysis"],
  ["poc_description", "Proof of concept"],
  ["poc_script_code", "PoC script"],
  ["remediation_steps", "Remediation"],
  ["evidence", "Evidence"],
];

function FindingDrawer({ runId, finding, onClose }: { runId: string; finding: Finding; onClose: () => void }) {
  const [full, setFull] = useState<Record<string, unknown> | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.finding(runId, finding.id).then(setFull).catch((e) => setError(String(e.message ?? e)));
  }, [runId, finding.id]);

  const text = (key: string) => {
    const v = full?.[key];
    if (v == null || v === "") return null;
    return typeof v === "string" ? v : JSON.stringify(v, null, 2);
  };
  const meta = [
    ["CVSS", finding.cvss],
    ["Endpoint", finding.endpoint && `${finding.method ?? ""} ${finding.endpoint}`.trim()],
    ["CWE", text("cwe")],
    ["CVE", text("cve")],
    ["Confidence", text("confidence")],
    ["Fix effort", text("fix_effort")],
    ["Reported", finding.timestamp],
    ["By agent", text("agent_name")],
  ].filter(([, v]) => v != null && v !== "");

  return (
    <div className="fixed inset-0 z-50 flex justify-end bg-black/60" onClick={onClose}>
      <aside
        className="h-full w-full max-w-2xl overflow-y-auto border-l border-line bg-ink p-6"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1 space-y-2">
            <SeverityBadge severity={finding.severity} />
            <h2 className="text-xl font-semibold text-white">{finding.title}</h2>
          </div>
          <button onClick={onClose} className="rounded p-1 text-slate-400 hover:bg-white/5 hover:text-white" aria-label="Close">
            <X className="h-5 w-5" />
          </button>
        </div>
        <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
          {meta.map(([k, v]) => (
            <div key={String(k)}>
              <dt className="text-xs text-slate-500">{k}</dt>
              <dd className="break-all text-slate-200">{String(v)}</dd>
            </div>
          ))}
        </dl>
        <ErrorBox message={error} />
        {!full && !error && <p className="mt-6 text-sm text-slate-500">Loading…</p>}
        <div className="mt-6 space-y-5">
          {SECTIONS.map(([key, label]) => {
            const value = text(key);
            if (!value) return null;
            return (
              <section key={key}>
                <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-bolt">{label}</h3>
                <pre
                  className={cx(
                    "whitespace-pre-wrap break-words rounded-lg border border-line bg-panel p-3 text-sm text-slate-200",
                    key === "poc_script_code" ? "font-mono text-xs" : "font-sans"
                  )}
                >
                  {value}
                </pre>
              </section>
            );
          })}
        </div>
      </aside>
    </div>
  );
}
