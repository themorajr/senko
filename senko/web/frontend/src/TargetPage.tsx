import { lazy, Suspense, useCallback, useEffect, useState } from "react";
import { Activity, ArrowLeftRight, Gauge, Bug, ClipboardList, Clock, Download, FileText, History, KeyRound, ListChecks, Network, Pause, Pencil, Play, ScrollText, Search, Square, Trash2, Workflow, Wrench, X, Zap } from "lucide-react";
import { api, ApiError, SEVERITIES, type Finding, type Severity, type Flow, type LlmProfiles, type Meta, type Problem, type Run, type RunMode, type SourceChanges, type SourceScope, type Target } from "./api";
import BoardPanel from "./BoardPanel";
import RunLogDrawer from "./RunLog";
import { BUDGET_HELP, TargetFields, draftFrom, formFrom, formProblems, formatUsd, parseBudget, type TargetForm } from "./TargetForm";
import { needsAnswer, pauseText } from "./runState";
// React Flow + dagre are the biggest part of the bundle: load them when the Agent flow tab opens.
const AgentFlow = lazy(() => import("./AgentFlow"));
const FlowLegend = lazy(() => import("./AgentFlow").then((m) => ({ default: m.FlowLegend })));
import LivePanel from "./LivePanel";
import MonitorPanel from "./MonitorPanel";
import ThunderlinePanel from "./Thunderline";
import AssetsPanel, { VerifyBadge } from "./AssetsPanel";
import { SentinelState } from "./GridFindings";
import DeleteRunDialog from "./DeleteRunDialog";
import CoveragePanel, { ComparePanel } from "./CoveragePanel";
import TrafficPanel from "./TrafficPanel";
import { EvidenceMark, EvidenceSection } from "./Evidence";
import ToolsPanel from "./ToolsPanel";
import { CLOSED_STATUSES, StatusBadge, StatusEditor } from "./FindingStatus";
import { TERMS, roleStyle } from "./roles";
import { SEV_COLOR, SEV_LABEL, SeverityBadge, SeverityChips } from "./charts";
import { Button, Card, EmptyState, ErrorBox, Fact, Overlay, PageHeader, PageSkeleton, Skeleton, StatusPill, TabBar, cx, inputClass, segGroup, segItem } from "./ui";

const ACTIVE = new Set(["queued", "running", "stopping", "pausing", "paused"]);

export type Tab = "overview" | "findings" | "assets" | "coverage" | "board" | "flow" | "live" | "thunderline" | "traffic" | "tools" | "runs";

const MODE_LABELS: Record<RunMode, string> = {
  mission: "Mission (team)",
  strix: "Classic (Strix)",
  blackboard: "Blackboard (retired)",
};

// STEP 7D: Blackboard mode is retired for new runs; old blackboard runs stay viewable.
function changedCount(c: SourceChanges): number {
  return (c.modified ?? 0) + (c.added ?? 0) + (c.deleted ?? 0);
}

function storedMode(value: string | null): RunMode {
  return value === "strix" || value === "mission" ? value : "mission";
}

export default function TargetPage({
  meta,
  targetId,
  autoStart,
  tab,
  onTab: setTab,
  onBack,
}: {
  meta: Meta | null;
  targetId: string;
  autoStart: boolean;
  /** The open tab lives in the page address, so refresh, Back and links keep it. */
  tab: Tab;
  onTab: (tab: Tab) => void;
  onBack: (tenantId: string | null) => void;
}) {
  const [target, setTarget] = useState<Target | null>(null);
  const [findings, setFindings] = useState<{ run_id: string | null; run_status?: string; findings: Finding[] } | null>(null);
  const [runId, setRunId] = useState<string | undefined>(undefined);
  const [open, setOpen] = useState<Finding | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null); // clears itself when the next poll works
  const [runBudget, setRunBudget] = useState(""); // "" = the target's budget
  const [changes, setChanges] = useState<SourceChanges | null>(null); // whitebox: since the last completed run
  const [sourceScope, setSourceScope] = useState<SourceScope>("full");
  const [busy, setBusy] = useState(false);
  const [started, setStarted] = useState(false);
  // Run views (graph, agent log, chat) take exactly the screen height and scroll inside their panels
  // on a wide screen. Below lg there is no room for that: the page scrolls and the panels get their own height.
  const fit = FIT_TABS.has(tab);
  const [flowRunId, setFlowRunId] = useState<string | undefined>(undefined);
  const [flow, setFlow] = useState<Flow | null>(null);
  const [liveAgent, setLiveAgent] = useState<string | null>(null);
  const [flowFinding, setFlowFinding] = useState<{ runId: string; finding: Finding } | null>(null);
  const [logRun, setLogRun] = useState<Run | null>(null);
  const [editing, setEditing] = useState(false);
  const modeKey = `senko.runMode.${targetId}`;
  const [runMode, setRunMode] = useState<RunMode>(() => storedMode(localStorage.getItem(modeKey)));
  const [boardRunId, setBoardRunId] = useState<string | undefined>(undefined);
  const [coverageRunId, setCoverageRunId] = useState<string | undefined>(undefined);
  const [trafficRunId, setTrafficRunId] = useState<string | undefined>(undefined);
  const [view, setView] = useState<"run" | "all">("run");
  const [registerRows, setRegisterRows] = useState<Finding[] | null>(null);
  const [verifying, setVerifying] = useState(false);
  const [deleting, setDeleting] = useState<Run | null>(null);
  const [sevOn, setSevOn] = useState<Severity[]>([]); // empty = every severity
  const [findQ, setFindQ] = useState("");

  const loadFlow = useCallback(() => {
    api.targetLive(targetId, flowRunId).then(setFlow).catch(() => undefined);
  }, [targetId, flowRunId]);

  const watching = tab === "flow" || tab === "live" || tab === "thunderline";
  const flowActive = !!flow?.active;
  // The latest run is over, but a newer one is active: keep polling until it shows.
  const newerRun = !flowRunId && !!target?.active;
  useEffect(() => {
    if (!watching) return;
    loadFlow();
    if (!flowActive && flow?.run_id && !newerRun) return;
    const timer = setInterval(loadFlow, 2500);
    return () => clearInterval(timer);
  }, [watching, loadFlow, flowActive, flow?.run_id, newerRun]);

  const load = useCallback(() => {
    api
      .target(targetId)
      .then((t) => {
        setTarget(t);
        setLoadError(null);
      })
      .catch((e) => setLoadError(String(e.message ?? e)));
    api.targetFindings(targetId, runId).then(setFindings).catch(() => undefined);
    if (view === "all") api.targetRegister(targetId).then((r) => setRegisterRows(r.findings)).catch(() => undefined);
  }, [targetId, runId, view]);

  // Senko reads the whole source folder for this, so ask when something can have changed, not on every poll.
  const whitebox = !!target?.whitebox;
  const sourceDir = target?.source_dir;
  const idle = !!target && !target.active;
  useEffect(() => {
    setChanges(null);
    if (!whitebox || !idle) return;
    let stop = false;
    const check = () =>
      api
        .sourceChanges(targetId)
        .then((c) => {
          if (stop) return;
          setChanges(c);
          if (!c.available) setSourceScope("full");
        })
        .catch(() => undefined);
    void check();
    window.addEventListener("focus", check); // back from the editor: the files may have changed
    return () => {
      stop = true;
      window.removeEventListener("focus", check);
    };
  }, [targetId, whitebox, sourceDir, idle]);

  const start = useCallback(async () => {
    const budget = runBudget.trim() ? parseBudget(runBudget) : undefined;
    if (budget === null) {
      setError(BUDGET_HELP);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.startRun(targetId, budget, runMode, whitebox ? sourceScope : "full");
      setSourceScope("full");
      setRunBudget("");
      setRunId(undefined);
      setFlowRunId(undefined);
      setFlow(null);
      setBoardRunId(undefined);
      setCoverageRunId(undefined);
      setTrafficRunId(undefined);
      setTab("flow");
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }, [targetId, load, runBudget, runMode, whitebox, sourceScope, setTab]);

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

  if (!target) return loadError ? <ErrorBox message={loadError} /> : <PageSkeleton blocks={4} />;
  const running = target.active;
  const working = target.active && !target.paused;
  const closed = (f: Finding) => CLOSED_STATUSES.has(f.status ?? "open") || f.verification === "false_positive";
  const allRows = (view === "all" ? registerRows : findings?.findings) ?? [];
  const sevCount = (s: Severity) => allRows.filter((f) => f.severity === s).length;
  const words = findQ.toLowerCase().split(/\s+/).filter(Boolean);
  const sorted = allRows
    .filter((f) => !sevOn.length || sevOn.includes(f.severity))
    .filter((f) => !words.length || words.every((w) => `${f.title} ${f.endpoint ?? ""} ${f.method ?? ""}`.toLowerCase().includes(w)))
    .sort(
    (a, b) =>
      Number(closed(a)) - Number(closed(b)) ||
      SEVERITIES.indexOf(a.severity) - SEVERITIES.indexOf(b.severity) ||
      (b.cvss ?? 0) - (a.cvss ?? 0)
  );
  // A changed-files run also lists the findings it keeps from earlier runs: those open in their own run.
  const openRunId = (f: Finding) => f.run_id ?? findings?.run_id ?? null;

  return (
    <div className={cx("flex flex-col gap-3", fit ? "senko-fit flex-1 lg:min-h-0" : "pb-2")}>
      <PageHeader
        rail={false}
        back={{ label: `${target.tenant_name ?? "Tenant"} targets`, onClick: () => onBack(target.tenant_id) }}
        title={
          <span className="flex items-center gap-3">
            <span className="min-w-0 truncate" title={target.name}>
              {target.name}
            </span>
            {target.paused && (
              <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-violet-500/40 bg-violet-500/10 px-2.5 py-0.5 font-sans text-xs font-medium text-violet-300">
                <Pause className="h-3 w-3" /> Paused
              </span>
            )}
            {working && (
              <span className="inline-flex shrink-0 items-center gap-2 rounded-full border border-bolt/40 bg-bolt/10 px-2.5 py-0.5 font-sans text-xs font-medium text-bolt-bright">
                <span className="senko-live" /> Running
              </span>
            )}
          </span>
        }
        actions={
          <>
          <Button kind="ghost" onClick={() => setEditing(true)} disabled={busy}>
            <Pencil className="h-4 w-4" /> Edit
          </Button>
          <Button
            kind="danger"
            disabled={running || busy}
            onClick={async () => {
              if (!window.confirm(`Delete ${target.name} and its run history?`)) return;
              setBusy(true);
              setError(null);
              try {
                await api.deleteTarget(target.id);
                onBack(target.tenant_id);
              } catch (e) {
                setError(`The target was not deleted: ${e instanceof ApiError ? e.message : String(e)}`);
                setBusy(false);
              }
            }}
          >
            <Trash2 className="h-4 w-4" /> Delete
          </Button>
          <div className="relative w-28 shrink-0" title="Budget for this run only (USD). Empty = the target's budget, 0 = unlimited.">
            <span className="pointer-events-none absolute left-2.5 top-2 text-sm text-slate-500">$</span>
            <input
              className={inputClass + " pl-6 font-mono"}
              inputMode="decimal"
              value={runBudget}
              onChange={(e) => setRunBudget(e.target.value)}
              placeholder={target.budget_usd ? String(target.budget_usd) : "no limit"}
              disabled={busy || running}
              aria-label="Budget for this run"
            />
          </div>
          <select
            className={inputClass + " !w-44 shrink-0"}
            value={runMode}
            onChange={(e) => {
              const mode = e.target.value as RunMode;
              setRunMode(mode);
              localStorage.setItem(modeKey, mode);
            }}
            disabled={busy || running}
            aria-label="Run mode"
            title={`Mission: one Strix session where ${roleStyle("main").label} leads, ${roleStyle("planner").label} plans and runs up to the target's ${TERMS.strikers} limit (default 3), and ${roleStyle("verifier").label} verifies findings. Classic: one Strix root agent that spawns sub-agents.`}
          >
            {(meta?.run_modes ?? ["mission", "strix"]).map((m) => (
              <option key={m} value={m}>
                {MODE_LABELS[m] ?? m}
              </option>
            ))}
          </select>
          {target.whitebox && (
            <select
              className={inputClass + " !w-48 shrink-0"}
              value={sourceScope}
              onChange={(e) => setSourceScope(e.target.value as SourceScope)}
              disabled={busy || running}
              aria-label="Source code to review"
              title={
                changes?.available
                  ? `Since the run of ${changes.baseline_at ? new Date(changes.baseline_at).toLocaleString() : "the last full review"}: ${changes.modified ?? 0} modified, ${changes.added ?? 0} added, ${changes.deleted ?? 0} deleted. Earlier findings are kept.`
                  : `Changed files only: ${changes?.reason || "checking the source folder"}`
              }
            >
              <option value="full">All source files</option>
              <option value="changed" disabled={!changes?.available}>
                {changes?.available ? `Changed files (${changedCount(changes)})` : "Changed files (none)"}
              </option>
            </select>
          )}
          <Button onClick={start} disabled={busy || running}>
            <Play className="h-4 w-4" /> <span className="whitespace-nowrap">Start run</span>
          </Button>
          </>
        }
      >
        <dl className="flex flex-wrap items-center gap-x-7 gap-y-1.5 rounded-xl border border-line bg-panel/70 px-4 py-2 2xl:gap-x-10">
          <Fact label="Guard">{target.guard_template}</Fact>
          <Fact label="Level">{target.run_level}</Fact>
          <Fact label="Model" title={target.model}>
            <span className="font-mono text-[13px]">{target.model || "profile default"}</span>
          </Fact>
          <Fact label="Budget">{target.budget_usd ? formatUsd(target.budget_usd) : "Unlimited"}</Fact>
          <Fact label={TERMS.strikers}>{target.max_workers ?? 3}</Fact>
          {(() => {
            const live = target.runs?.find((r) => ACTIVE.has(r.status));
            return live ? (
              <Fact label="Spent this run">
                <span className="text-bolt-bright">{formatUsd(live.cost_usd ?? 0)}</span>
                {live.budget_usd ? <span className="text-slate-500"> of {formatUsd(live.budget_usd)}</span> : null}
              </Fact>
            ) : (
              <Fact label="Runs">{target.run_count}</Fact>
            );
          })()}
          {target.test_window?.start && (
            <Fact label="Test window" title="Senko pauses the run outside this window and resumes it when it opens">
              <span className="inline-flex items-center gap-1">
                <Clock className="h-3.5 w-3.5 text-slate-500" /> {target.test_window.start}-{target.test_window.end} ({target.test_window.tz})
              </span>
            </Fact>
          )}
          {target.auth?.enabled && (
            <Fact label="Login" title="Agents log in with the test account">
              <span className="inline-flex items-center gap-1 text-bolt-bright">
                <KeyRound className="h-3.5 w-3.5" /> Test account
                {target.auth.otp_mode === "totp" ? " + TOTP" : target.auth.otp_mode === "operator" ? " + OTP from you" : ""}
              </span>
            </Fact>
          )}
          {target.whitebox && (
            <Fact label="Whitebox" title={target.source_dir}>
              <span className="font-mono text-[13px]">{target.source_dir}</span>
              {target.source_read_only === false ? "" : <span className="text-slate-500"> (read-only)</span>}
            </Fact>
          )}
          {target.bulk && <Fact label="Mode">Bulk</Fact>}
        </dl>
      </PageHeader>
      <ErrorBox message={error ?? loadError} />

      <div className="z-20 -mx-4 shrink-0 bg-ink/85 px-4 backdrop-blur-md sm:-mx-6 sm:px-6 md:sticky md:top-0 lg:-mx-8 lg:px-8 2xl:-mx-12 2xl:px-12">
      <TabBar
        active={tab}
        onPick={setTab}
        tabs={(
          [
            ["overview", "Overview", Gauge],
            ["findings", "Findings", Bug],
            ["assets", "Assets", Network],
            ["coverage", "Coverage", ListChecks],
            ["board", TERMS.grid, ClipboardList],
            ["flow", "Agent flow", Workflow],
            ["live", "Live agents", Activity],
            ["thunderline", "Thunderline", Zap],
            ["traffic", "Traffic", ArrowLeftRight],
            ["tools", "Tools", Wrench],
            ["runs", "Runs", History],
          ] as const
        ).map(([id, label, Icon]) => ({
          id,
          label,
          icon: Icon,
          extra: (id === "overview" || id === "flow" || id === "live" || id === "thunderline" || id === "board" || id === "coverage" || id === "traffic") && working && (
            <span className="senko-live ml-0.5" title="Live: updates while the run works" />
          ),
        }))}
      />
      </div>

      <div key={tab} className={cx("senko-tab", fit ? "flex flex-1 flex-col gap-3 lg:min-h-0" : "space-y-6 pt-3")}>

      {tab === "overview" && (
        <MonitorPanel
          target={target}
          onTab={setTab}
          onOpenLog={setLogRun}
          onOpenFinding={(rid, finding) => setFlowFinding({ runId: rid, finding })}
        />
      )}

      {tab === "findings" && (
        <div className="space-y-6">
          <div className="grid gap-3 md:grid-cols-3 3xl:grid-cols-4">
            <Card>
              <p className="senko-eyebrow text-bolt">{target.bulk ? "Targets" : "Target"}</p>
              <ul className="mt-2 space-y-1 break-all font-mono text-sm text-slate-200">
                {target.scope.map((s) => (
                  <li key={s}>{s}</li>
                ))}
                {!target.scope.length && <li className="text-slate-400">Source code only: {target.source_dir}</li>}
              </ul>
            </Card>
            <Card>
              <p className="senko-eyebrow text-red-300">Exclude</p>
              <ul className="mt-2 space-y-1 break-all font-mono text-sm text-slate-200">
                {target.exclude.length ? target.exclude.map((s) => <li key={s}>{s}</li>) : <li className="text-slate-500">Nothing excluded</li>}
              </ul>
            </Card>
            <Card>
              <p className="senko-eyebrow text-slate-400">Posture</p>
              <p className="mt-2 text-2xl font-semibold text-white">{target.finding_count}</p>
              <p className="mb-2 text-xs text-slate-500">open findings · {target.run_count} runs</p>
              <SeverityChips counts={target.severity} />
            </Card>
          {target.goal && (
            <Card className="md:col-span-3 3xl:col-span-1">
              <p className="senko-eyebrow text-bolt">Goal</p>
              <p className="mt-2 text-sm text-slate-200">{target.goal}</p>
            </Card>
          )}
          </div>

          <section className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-3">
                <h2 className="text-lg font-semibold text-white">Findings</h2>
                <div className="inline-flex overflow-hidden rounded-lg border border-line text-xs">
                  {(
                    [
                      ["run", "Latest run"],
                      ["all", "All runs"],
                    ] as const
                  ).map(([id, label]) => (
                    <button
                      key={id}
                      onClick={() => setView(id)}
                      className={cx("px-2.5 py-1", view === id ? "bg-bolt/15 text-bolt-bright" : "text-slate-400 hover:text-white")}
                      title={id === "all" ? "Every distinct finding over all runs, with its status" : "The findings of one run"}
                    >
                      {label}
                    </button>
                  ))}
                </div>
              </div>
              <div className={segGroup} role="group" aria-label="Export">
                <a className={segItem} href={api.targetReportUrl(target.id, "html", false)} target="_blank" rel="noreferrer" title="Open the report (print it to PDF from the browser)">
                  <FileText className="h-3.5 w-3.5" /> Report
                </a>
                <a className={segItem} href={api.targetReportUrl(target.id, "html")} download title="Download the report as HTML">
                  <Download className="h-3.5 w-3.5" /> HTML
                </a>
                <a className={segItem} href={api.targetReportUrl(target.id, "md")} download title="Download the report as Markdown">
                  Markdown
                </a>
                <a className={segItem} href={api.targetCsvUrl(target.id)} download title="Every finding over all runs, with its status (opens in Excel)">
                  CSV
                </a>
              </div>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              {view === "run" && findings?.run_id && (
                <span className="text-xs text-slate-500">
                  from run {findings.run_id.slice(4)} {findings.run_status && `(${findings.run_status})`}
                  {allRows.some((f) => f.run_id && f.run_id !== findings.run_id) && ", with the findings kept from earlier runs"}
                  {runId && (
                    <button className="ml-2 text-bolt hover:underline" onClick={() => setRunId(undefined)}>
                      show latest
                    </button>
                  )}
                </span>
              )}
              {view === "all" && <span className="text-xs text-slate-500">Each finding once, newest report first. Closed ones are listed last.</span>}
            </div>
            {allRows.length > 0 && (
              <div className="flex flex-wrap items-center gap-2 rounded-xl border border-line bg-panel/60 p-2">
                <div className="relative min-w-[220px] flex-1 sm:max-w-sm">
                  <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-slate-500" aria-hidden />
                  <input
                    className={inputClass + " h-9 pl-8"}
                    value={findQ}
                    onChange={(e) => setFindQ(e.target.value)}
                    placeholder="Filter by title or endpoint"
                    aria-label="Filter findings by title or endpoint"
                  />
                </div>
                <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Severity">
                  {SEVERITIES.map((s) => {
                    const on = sevOn.includes(s);
                    const n = sevCount(s);
                    return (
                      <button
                        key={s}
                        aria-pressed={on}
                        disabled={!n && !on}
                        onClick={() => setSevOn(on ? sevOn.filter((x) => x !== s) : [...sevOn, s])}
                        className={cx(
                          "inline-flex h-8 items-center gap-1.5 rounded-full border px-3 text-xs font-medium disabled:opacity-35",
                          on ? "border-bolt/60 bg-bolt/10 text-white" : "border-line-strong text-slate-300 hover:border-slate-500"
                        )}
                      >
                        <span className="h-2 w-2 rounded-full" style={{ background: SEV_COLOR[s] }} aria-hidden />
                        {SEV_LABEL[s]}
                        <span className="font-mono text-[11px] text-slate-500">{n}</span>
                      </button>
                    );
                  })}
                  {(sevOn.length > 0 || findQ) && (
                    <button onClick={() => { setSevOn([]); setFindQ(""); }} className="ml-1 text-xs text-bolt hover:underline">
                      Clear
                    </button>
                  )}
                </div>
                <span className="ml-auto pr-2 text-xs text-slate-500" aria-live="polite">
                  {sorted.length} of {allRows.length}
                </span>
              </div>
            )}
            {!sorted.length && (
              allRows.length ? (
                <EmptyState icon={Search} title="No findings match the filter">
                  <button onClick={() => { setSevOn([]); setFindQ(""); }} className="text-bolt hover:underline">
                    Clear the filter
                  </button>
                </EmptyState>
              ) : (
                <EmptyState icon={Bug} title={running ? "Scanning, nothing reported yet" : target.runs?.length ? "No findings" : "Not scanned yet"}>
                  {running
                    ? "Findings appear here as soon as agents report them."
                    : target.runs?.length
                      ? "The last run reported no vulnerabilities."
                      : "Start a run to look for vulnerabilities on this target."}
                </EmptyState>
              )
            )}
            {sorted.length > 0 && (
              <div className="overflow-hidden rounded-xl border border-line">
                {sorted.map((f) => (
                  <div
                    key={(f.fkey ?? "") + f.id + (f.run_id ?? "")}
                    role="button"
                    tabIndex={0}
                    onClick={() => setOpen(f)}
                    onKeyDown={(e) => e.key === "Enter" && setOpen(f)}
                    style={{ boxShadow: `inset 3px 0 0 ${SEV_COLOR[f.severity]}` }}
                    className={cx(
                      "flex w-full cursor-pointer items-center gap-3 border-b border-line bg-panel px-5 py-3 text-left last:border-b-0 hover:bg-raise",
                      closed(f) && "opacity-55"
                    )}
                  >
                    <SeverityBadge severity={f.severity} />
                    <span className={cx("min-w-0 flex-1 truncate text-sm text-slate-100", closed(f) && "line-through decoration-slate-600")}>{f.title}</span>
                    {view === "all" && (f.seen_in ?? 0) > 1 && <span className="text-[11px] text-slate-500">{f.seen_in} runs</span>}
                    <StatusBadge finding={f} />
                    <VerifyBadge status={f.verification} />
                    <EvidenceMark finding={f} />
                    {f.endpoint && <span className="hidden max-w-[40%] truncate font-mono text-xs text-slate-500 md:block">{f.method ? `${f.method} ` : ""}{f.endpoint}</span>}
                    {f.cvss != null && <span className="font-mono text-xs text-slate-400">CVSS {f.cvss}</span>}
                    {f.sentinel && (
                      <SentinelState
                        finding={f.sentinel}
                        showVerdict={false}
                        busy={verifying}
                        onVerify={() => {
                          const link = f.sentinel!;
                          setVerifying(true);
                          setError(null);
                          api
                            .verifyFinding(link.run_id, link.finding_id)
                            .then(load)
                            .catch((e) => setError(e instanceof ApiError ? e.message : String(e)))
                            .finally(() => setVerifying(false));
                        }}
                      />
                    )}
                  </div>
                ))}
              </div>
            )}
          </section>
        </div>
      )}

      {watching && (
        <FlowHeader
          flow={flow}
          picked={!!flowRunId}
          onLatest={() => {
            setFlowRunId(undefined);
            setFlow(null);
          }}
        />
      )}

      {tab === "flow" && flow?.ready && (
        <Suspense fallback={<Skeleton className="min-h-[320px] flex-1 rounded-xl" />}>
        <div className="flex flex-1 flex-col gap-3 lg:min-h-0">
          <FlowLegend mission={flow.mode === "mission"} />
          <AgentFlow
            flow={flow}
            onOpenAgent={(id) => {
              setLiveAgent(id);
              setTab("live");
            }}
            onOpenFinding={(fid) => {
              const n = flow.nodes.find((x) => x.finding_id === fid);
              if (!n || !flow.run_id) return;
              const shownRun = flow.run_id;
              setFlowFinding({
                runId: shownRun,
                finding: {
                  id: fid,
                  title: n.label,
                  severity: n.severity ?? "info",
                  cvss: n.cvss ?? null,
                  target: null,
                  endpoint: n.endpoint ?? null,
                  method: null,
                  timestamp: n.at ?? null,
                },
              });
              // The graph node has only the basics: fetch the real finding for its status, evidence and Retest.
              api
                .targetFindings(targetId, shownRun)
                .then((r) => {
                  const real = r.findings.find((f) => f.id === fid);
                  if (real) setFlowFinding((cur) => (cur?.runId === shownRun && cur.finding.id === fid ? { runId: shownRun, finding: real } : cur));
                })
                .catch(() => undefined);
            }}
          />
        </div>
        </Suspense>
      )}

      {tab === "live" && flow?.ready && (
        <LivePanel flow={flow} agentId={liveAgent} onSelectAgent={setLiveAgent} onSteered={loadFlow} />
      )}

      {tab === "thunderline" && flow?.ready && flow.run_id && (
        <ThunderlinePanel runId={flow.run_id} agents={flow.agents} active={!!flow.active} board={flow.mode === "blackboard"} />
      )}

      {tab === "assets" && <AssetsPanel targetId={targetId} live={!!running} />}

      {tab === "tools" && <ToolsPanel targetId={targetId} live={!!running} />}

      {tab === "traffic" && <TrafficPanel targetId={target.id} runs={target.runs ?? []} runId={trafficRunId} onPickRun={setTrafficRunId} />}

      {tab === "coverage" && <CoveragePanel runs={target.runs ?? []} runId={coverageRunId} onPickRun={setCoverageRunId} />}

      {tab === "board" &&
        (() => {
          const shown = boardRunId ?? target.runs?.find((r) => r.mode === "blackboard" || r.mode === "mission")?.id;
          if (!shown)
            return (
              <EmptyState icon={ClipboardList} title="No Mission run yet">
                Pick <b className="text-slate-300">Mission (team)</b> next to Start run: {roleStyle("main").label},{" "}
                {roleStyle("planner").label} and the {TERMS.strikers} share their facts, leads and findings on the {TERMS.grid}.
              </EmptyState>
            );
          return <BoardPanel key={shown} runId={shown} roles={meta?.board_roles} />;
        })()}

      {tab === "runs" && (
        <div className="space-y-4">
          <ComparePanel targetId={targetId} refreshKey={target.runs?.filter((r) => !ACTIVE.has(r.status)).length ?? 0} />
          <section className="space-y-2">
                    {!target.runs?.length && <EmptyState icon={History} title="No runs yet">Use Start run above. Each run and its log will be listed here.</EmptyState>}
            {target.runs?.map((r) => (
              <div
                key={r.id}
                onClick={() => setLogRun(r)}
                title="Open the run log"
                className={cx(
                  "cursor-pointer rounded-xl border bg-panel px-5 py-3.5 hover:border-bolt/60 hover:bg-raise",
                  findings?.run_id === r.id ? "border-bolt/50" : "border-line"
                )}
              >
                <div className="flex flex-wrap items-center gap-3" onClick={(e) => (e.target as HTMLElement).closest("button") && e.stopPropagation()}>
                  <StatusPill status={r.status} />
                  <span className="font-mono text-[13px] text-slate-200">{r.run_name ?? r.id}</span>
                  {(r.mode === "blackboard" || r.mode === "mission") && (
                    <span className="rounded border border-bolt/40 px-1.5 py-0.5 text-[11px] uppercase text-bolt-bright">{r.mode}</span>
                  )}
                  {r.mode === "verify" && (
                    <span
                      className={cx("inline-flex items-center gap-1 rounded border px-1.5 py-0.5 text-[11px] uppercase", roleStyle("verifier").border, roleStyle("verifier").text)}
                      title="An on-demand Sentinel that verifies one finding of an earlier mission"
                    >
                      {roleStyle("verifier").label}
                      {r.status === "queued" && (r.pause_reason === "window" ? " · waits for the test window" : " · in queue")}
                    </span>
                  )}
                  {r.source_scope === "changed" && (
                    <span className="rounded border border-line-strong px-1.5 py-0.5 text-[11px] uppercase text-slate-300" title="Reviewed only the source files that changed since an earlier run">
                      Changed files
                    </span>
                  )}
                  <span className="text-xs text-slate-500">
                    {r.max_turns} turns · {r.model}
                    {r.llm_profile ? ` (${r.llm_profile})` : ""} · {r.finding_count ?? 0} findings
                  </span>
                  <span
                    className={cx(
                      "rounded border px-1.5 py-0.5 font-mono text-[11px]",
                      r.budget_usd && (r.cost_usd ?? 0) >= r.budget_usd * 0.9
                        ? "border-amber-500/40 text-amber-200"
                        : "border-line text-slate-300"
                    )}
                    title="LLM spend reported by the engine (best effort)"
                  >
                    {formatUsd(r.cost_usd ?? (r.started_at ? 0 : null))}
                    {r.budget_usd ? ` / ${formatUsd(r.budget_usd)}` : ""}
                  </span>
                  <span className="ml-auto text-xs text-slate-500">{new Date(r.created_at).toLocaleString()}</span>
                  <Button size="sm" kind="ghost" onClick={() => setLogRun(r)}>
                    <ScrollText className="h-3.5 w-3.5" /> Log
                  </Button>
                  {findings?.run_id !== r.id && (r.finding_count ?? 0) > 0 && (
                    <Button size="sm" kind="ghost" onClick={() => setRunId(r.id)}>
                      View findings
                    </Button>
                  )}
                  {(r.mode === "blackboard" || (r.mode === "verify" && r.parent_run_id)) && (
                    <Button
                      size="sm"
                      kind="ghost"
                      onClick={() => {
                        setBoardRunId(r.mode === "verify" ? r.parent_run_id : r.id);
                        setTab("board");
                      }}
                    >
                      <ClipboardList className="h-3.5 w-3.5" /> {TERMS.grid}
                    </Button>
                  )}
                  <Button
                    size="sm"
                    kind="ghost"
                    onClick={() => {
                      setFlowRunId(r.id);
                      setFlow(null);
                      setTab("flow");
                    }}
                  >
                    <Workflow className="h-3.5 w-3.5" /> Agent flow
                  </Button>
                  {r.started_at && (
                    <Button
                      size="sm"
                      kind="ghost"
                      onClick={() => {
                        setCoverageRunId(r.id);
                        setTab("coverage");
                      }}
                    >
                      <ListChecks className="h-3.5 w-3.5" /> Coverage
                    </Button>
                  )}
                  {r.started_at && (
                    <Button
                      size="sm"
                      kind="ghost"
                      onClick={() => {
                        setTrafficRunId(r.id);
                        setTab("traffic");
                      }}
                    >
                      <ArrowLeftRight className="h-3.5 w-3.5" /> Traffic
                    </Button>
                  )}
                  {r.status === "running" && r.mode !== "blackboard" && (
                    <Button
                      size="sm"
                      kind="ghost"
                      title="Stop the engine but keep the session; Resume continues where it stopped"
                      onClick={() => api.pauseRun(r.id).then(load).catch((e) => setError(e instanceof ApiError ? e.message : String(e)))}
                    >
                      <Pause className="h-3.5 w-3.5" /> Pause
                    </Button>
                  )}
                  {r.status === "paused" && !needsAnswer(r) && (
                    <Button
                      size="sm"
                      kind="ghost"
                      onClick={() => api.resumeRun(r.id).then(load).catch((e) => setError(e instanceof ApiError ? e.message : String(e)))}
                    >
                      <Play className="h-3.5 w-3.5" /> Resume
                    </Button>
                  )}
                  {ACTIVE.has(r.status) && r.status !== "stopping" && r.status !== "pausing" && (
                    <Button size="sm" kind="danger" onClick={() => api.stopRun(r.id).then(load).catch((e) => setError(String(e.message ?? e)))}>
                      <Square className="h-3.5 w-3.5" /> Stop
                    </Button>
                  )}
                  {!ACTIVE.has(r.status) && (
                    <Button size="sm" kind="ghost" title="Delete this run and its data for good" onClick={() => setDeleting(r)}>
                      <Trash2 className="h-3.5 w-3.5 text-red-300" /> Delete
                    </Button>
                  )}
                </div>
                {r.status === "paused" && (
                  <p className="mt-2 text-xs text-violet-300">
                    Paused: {pauseText(r)}
                    {r.pause_reason === "window" && target.test_window?.start
                      ? ` (${target.test_window.start}-${target.test_window.end} ${target.test_window.tz})`
                      : ""}
                    .
                  </p>
                )}
                {r.status === "failed" && r.error && (
                  <pre className="mt-3 max-h-48 overflow-auto whitespace-pre-wrap rounded-md bg-black/60 p-3 font-mono text-xs text-red-300">{r.error}</pre>
                )}
              </div>
            ))}
          </section>
        </div>
      )}

      </div>

      {logRun && <RunLogDrawer run={logRun} onClose={() => setLogRun(null)} />}
      {deleting && (
        <DeleteRunDialog
          run={deleting}
          onClose={() => setDeleting(null)}
          onDeleted={() => {
            const gone = deleting.id;
            setDeleting(null);
            if (runId === gone) setRunId(undefined);
            if (flowRunId === gone) {
              setFlowRunId(undefined);
              setFlow(null);
            }
            if (boardRunId === gone) setBoardRunId(undefined);
            if (coverageRunId === gone) setCoverageRunId(undefined);
            if (trafficRunId === gone) setTrafficRunId(undefined);
            load();
          }}
        />
      )}
      {editing && (
        <EditTargetDrawer
          meta={meta}
          target={target}
          onClose={() => setEditing(false)}
          onSaved={() => {
            setEditing(false);
            load();
          }}
        />
      )}
      {open && openRunId(open) && (
        <FindingDrawer
          runId={openRunId(open)!}
          targetId={target.id}
          finding={open}
          onClose={() => setOpen(null)}
          onStatus={(f) => {
            setOpen(f);
            load();
          }}
        />
      )}
      {flowFinding && (
        <FindingDrawer
          runId={flowFinding.runId}
          targetId={target.id}
          finding={flowFinding.finding}
          onClose={() => setFlowFinding(null)}
          onStatus={(finding) => {
            setFlowFinding({ runId: flowFinding.runId, finding });
            load();
          }}
        />
      )}
    </div>
  );
}

const FIT_TABS = new Set<Tab>(["flow", "live", "thunderline"]);

function FlowHeader({ flow, picked, onLatest }: { flow: Flow | null; picked: boolean; onLatest: () => void }) {
  if (!flow) return <Skeleton className="h-11 w-full shrink-0 rounded-xl" />;
  if (!flow.run_id) return <EmptyState icon={Workflow} title="No runs yet">Start a run to watch its agents and how they hand work to each other.</EmptyState>;
  const c = flow.counts ?? {};
  const live = flow.agents.filter((a) => a.status === "running" || a.status === "waiting").length;
  return (
    <div className="flex shrink-0 flex-wrap items-center gap-x-4 gap-y-2 rounded-xl border border-line bg-panel px-4 py-2 text-sm">
      {flow.run_status && <StatusPill status={flow.run_status} />}
      <span className="font-mono text-xs text-slate-500">run {flow.run_id.slice(4)}</span>
      {flow.ready ? (
        <>
          <span className="text-slate-300">
            <b className="text-white">{flow.agents.length}</b> agents{live > 0 && flow.run_status !== "paused" && <span className="text-bolt-bright"> ({live} working)</span>}
          </span>
          <span className="text-slate-300"><b className="text-white">{c.fact ?? 0}</b> facts</span>
          <span className="text-slate-300"><b className="text-white">{c.vuln ?? 0}</b> vulns</span>
          <span className="text-slate-300"><b className="text-white">{c.hint ?? 0}</b> hints</span>
        </>
      ) : (
        <span className="text-slate-500">{flow.active ? "Starting the engine… agents appear here in a few seconds." : "This run left no agent data."}</span>
      )}
      {flow.active && <span className="ml-auto text-xs text-slate-500">updates every 2.5 s</span>}
      {picked && (
        <button className={cx("text-xs text-bolt hover:underline", !flow.active && "ml-auto")} onClick={onLatest}>
          show latest run
        </button>
      )}
    </div>
  );
}

const SECTIONS: [string, string][] = [
  ["description", "Description"],
  ["impact", "Impact"],
  ["technical_analysis", "Technical analysis"],
  ["poc_description", "Proof of concept"],
  ["poc_script_code", "PoC script"],
  ["evidence", "Observed evidence (write-up)"],
  ["counterevidence", "Counterevidence considered"],
  ["confidence_rationale", "Why this confidence"],
  ["remediation_steps", "Remediation"],
];

/** A stored time in the reader's own format and zone (as is when it cannot be read). */
function when(at: string | null | undefined): string | null {
  if (!at) return null;
  const d = new Date(at);
  return Number.isNaN(d.getTime()) ? at : d.toLocaleString();
}

function FindingDrawer({
  runId,
  targetId,
  finding,
  onClose,
  onStatus,
}: {
  runId: string;
  targetId?: string;
  finding: Finding;
  onClose: () => void;
  onStatus?: (f: Finding) => void;
}) {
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
    ["Proof basis", finding.proof_basis === "live" ? "Live (recorded traffic)" : finding.proof_basis === "static" ? "Static (source code)" : null],
    ["CVE", text("cve")],
    ["Confidence", text("confidence")],
    ["Fix effort", text("fix_effort")],
    ["Reported", when(finding.timestamp)],
    ["First seen", when(finding.first_seen)],
    ["Last seen", when(finding.last_seen)],
    ["By agent", text("agent_name")],
  ].filter(([, v]) => v != null && v !== "");

  return (
    <Overlay className="z-50 flex justify-end bg-black/60" onClose={onClose}>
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
        {targetId && onStatus && finding.fkey && <StatusEditor key={finding.fkey} targetId={targetId} finding={finding} onSaved={onStatus} />}
        <dl className="mt-4 grid grid-cols-2 gap-x-4 gap-y-2 text-sm">
          {meta.map(([k, v]) => (
            <div key={String(k)}>
              <dt className="text-xs text-slate-500">{k}</dt>
              <dd className="break-all text-slate-200">{String(v)}</dd>
            </div>
          ))}
        </dl>
        <ErrorBox message={error} />
        {targetId && finding.fkey && <EvidenceSection targetId={targetId} finding={finding} />}
        {!full && !error && <p className="mt-6 text-sm text-slate-500">Loading…</p>}
        <div className="mt-6 space-y-5">
          {SECTIONS.map(([key, label]) => {
            const value = text(key);
            if (!value) return null;
            return (
              <section key={key}>
                <h3 className="mb-1.5 senko-eyebrow text-bolt">{label}</h3>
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
    </Overlay>
  );
}

function EditTargetDrawer({
  meta,
  target,
  onClose,
  onSaved,
}: {
  meta: Meta | null;
  target: Target;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [form, setForm] = useState<TargetForm>(() => formFrom(target, true, target.auth));
  const [touched, setTouched] = useState(false);
  const [profiles, setProfiles] = useState<LlmProfiles | null>(null);
  const [problems, setProblems] = useState<Problem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (patch: Partial<TargetForm>) => {
    setTouched(true);
    setForm((f) => ({ ...f, ...patch }));
  };
  // Escape, the X and a click outside: easy to hit by accident, so ask before dropping edits.
  const leave = () => {
    if (!touched || window.confirm("Close without saving? Your changes to this target will be lost.")) onClose();
  };

  useEffect(() => {
    api
      .profiles()
      .then((p) => {
        setProfiles(p);
        // A deleted profile falls back to the default.
        setForm((f) => (f.profileId && !p.profiles.some((x) => x.id === f.profileId) ? { ...f, profileId: "" } : f));
      })
      .catch(() => undefined);
  }, []);

  const save = async () => {
    if (formProblems(form).length) {
      setError("Fix the fields marked in red first.");
      return;
    }
    setBusy(true);
    setError(null);
    setProblems([]);
    try {
      await api.updateTarget(target.id, draftFrom(form));
      onSaved();
    } catch (e) {
      if (e instanceof ApiError) {
        setProblems(e.problems);
        setError(e.message);
      } else setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Overlay className="z-50 flex justify-end bg-black/60" onClose={leave}>
      <aside className="h-full w-full max-w-3xl overflow-y-auto border-l border-line bg-ink p-6" onClick={(e) => e.stopPropagation()}>
        <div className="mb-5 flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <h2 className="text-xl font-semibold text-white">Edit target</h2>
            <p className="mt-1 text-sm text-slate-400">
              {target.active ? "A run is in progress: it keeps its old settings. Changes apply from the next run." : "Changes apply from the next run."}
            </p>
          </div>
          <button onClick={leave} className="rounded p-1 text-slate-400 hover:bg-white/5 hover:text-white" aria-label="Close">
            <X className="h-5 w-5" />
          </button>
        </div>
        <TargetFields form={form} set={set} meta={meta} profiles={profiles} problems={problems} tenantId={target.tenant_id} />
        <div className="mt-5">
          <ErrorBox message={error} />
        </div>
        <div className="senko-actionbar in-drawer mt-3 flex gap-2">
          <Button onClick={save} disabled={busy}>
            <Pencil className="h-4 w-4" /> {busy ? "Saving…" : "Save changes"}
          </Button>
          <Button kind="ghost" onClick={onClose}>
            Cancel
          </Button>
        </div>
      </aside>
    </Overlay>
  );
}
