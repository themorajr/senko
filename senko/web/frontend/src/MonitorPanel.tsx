import { useCallback, useEffect, useMemo, useState } from "react";
import { Activity, AlertTriangle, Bug, Clock, Cpu, Gauge, ListChecks, MessageSquareWarning, ScrollText, Timer, Workflow, Wrench } from "lucide-react";
import { api, SEVERITIES, type Board, type Coverage, type CoverageOutcome, type Finding, type Flow, type InputRequest, type Run, type Severity, type Target } from "./api";
import { CoverageBar, OUTCOME_STYLE } from "./CoveragePanel";
import { SEV_COLOR, SeverityBadge, SeverityStrip } from "./charts";
import { roleStyle, TERMS } from "./roles";
import { pauseText } from "./runState";
import { formatUsd } from "./TargetForm";
import { Button, Card, EmptyState, Skeleton, StatusPill, cx } from "./ui";

const ACTIVE = new Set(["queued", "running", "stopping", "pausing", "paused"]);

type SevCounts = Record<Severity, number>;

function duration(ms: number): string {
  if (ms < 0) ms = 0;
  const s = Math.floor(ms / 1000);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return h ? `${h}h ${String(m).padStart(2, "0")}m` : `${m}m ${String(sec).padStart(2, "0")}s`;
}

function ago(iso: string | null | undefined, now: number): string {
  if (!iso) return "–";
  const d = Math.max(0, now - new Date(iso).getTime()) / 1000;
  if (d < 60) return `${Math.floor(d)}s ago`;
  if (d < 3600) return `${Math.floor(d / 60)}m ago`;
  if (d < 86400) return `${Math.floor(d / 3600)}h ago`;
  return `${Math.floor(d / 86400)}d ago`;
}

const AGENT_DOT: Record<string, string> = {
  running: "bg-bolt senko-live",
  waiting: "bg-amber-400",
  completed: "bg-emerald-400",
  finished: "bg-emerald-400",
  failed: "bg-red-500",
  error: "bg-red-500",
  stopped: "bg-slate-500",
};

/** One labelled number in the monitor's KPI row. */
function Kpi({
  icon: Icon,
  label,
  value,
  sub,
  tone = "plain",
  onClick,
  children,
}: {
  icon: typeof Bug;
  label: string;
  value: string | number;
  sub?: React.ReactNode;
  tone?: "plain" | "bolt" | "alert";
  onClick?: () => void;
  children?: React.ReactNode;
}) {
  const body = (
    <>
      {tone !== "plain" && (
        <span
          aria-hidden
          className={cx("absolute inset-y-0 left-0 w-[3px]", tone === "alert" ? "bg-[#ff4d6d] shadow-[0_0_12px_rgba(255,77,109,0.8)]" : "bg-bolt shadow-[0_0_12px_rgba(31,182,255,0.9)]")}
        />
      )}
      <div className="flex items-center gap-1.5 text-[13px] text-slate-400">
        <Icon className="h-3.5 w-3.5 text-slate-500" /> {label}
      </div>
      <p className={cx("mt-1 font-display text-[1.9rem] font-semibold leading-none", tone === "alert" ? "text-[#ff8fa3]" : tone === "bolt" ? "text-bolt-bright" : "text-white")}>
        {value}
      </p>
      {sub && <div className="mt-2 text-xs text-slate-500">{sub}</div>}
      {children}
    </>
  );
  const cls = cx(
    "relative flex flex-col items-stretch justify-start overflow-hidden rounded-xl border bg-panel px-4 py-3.5 text-left",
    tone === "alert" ? "border-[#ff4d6d]/40" : tone === "bolt" ? "border-bolt/35" : "border-line",
  );
  return onClick ? (
    <button onClick={onClick} className={cx(cls, "transition-colors hover:border-line-strong")}>
      {body}
    </button>
  ) : (
    <div className={cls}>{body}</div>
  );
}

/** A thin meter: used for budget and coverage. */
function Meter({ value, max, warnAt = 0.8 }: { value: number; max: number; warnAt?: number }) {
  const pct = max > 0 ? Math.min(1, value / max) : 0;
  const color = pct >= 0.95 ? "#ff4d6d" : pct >= warnAt ? "#ff8a3d" : "#1fb6ff";
  return (
    <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-white/[0.06]" role="meter" aria-valuenow={Math.round(pct * 100)} aria-valuemin={0} aria-valuemax={100}>
      <div className="h-full rounded-full transition-[width] duration-500" style={{ width: `${pct * 100}%`, background: color, boxShadow: `0 0 10px ${color}99` }} />
    </div>
  );
}

/**
 * The Overview tab: one screen to monitor a target's current (or latest) run.
 * Run status, time, spend, agents, findings, coverage, Mission plan and what
 * waits for the operator, refreshed every few seconds while the run is active.
 */
export default function MonitorPanel({
  target,
  onTab,
  onOpenLog,
  onOpenFinding,
}: {
  target: Target;
  onTab: (tab: "findings" | "flow" | "live" | "coverage" | "board" | "thunderline" | "runs") => void;
  onOpenLog: (run: Run) => void;
  onOpenFinding: (runId: string, f: Finding) => void;
}) {
  const runs = useMemo(() => (target.runs ?? []).filter((r) => r.mode !== "verify"), [target.runs]);
  const run = runs.find((r) => ACTIVE.has(r.status)) ?? runs[0];
  const live = !!run && ACTIVE.has(run.status);
  const previous = run ? runs.find((r) => r.id !== run.id && !ACTIVE.has(r.status) && new Date(r.created_at) < new Date(run.created_at)) : undefined;

  const [flow, setFlow] = useState<Flow | null>(null);
  const [findings, setFindings] = useState<Finding[] | null>(null);
  const [coverage, setCoverage] = useState<Coverage | null>(null);
  const [board, setBoard] = useState<Board | null>(null);
  const [requests, setRequests] = useState<InputRequest[]>([]);
  const [now, setNow] = useState(() => Date.now());

  const runId = run?.id;
  const mission = run?.mode === "mission" || run?.mode === "blackboard";
  const load = useCallback(() => {
    if (!runId) return;
    api.targetLive(target.id, runId).then(setFlow).catch(() => undefined);
    api.targetFindings(target.id, runId).then((r) => setFindings(r.findings)).catch(() => undefined);
    api.runCoverage(runId).then(setCoverage).catch(() => setCoverage(null));
    if (mission) api.board(runId).then(setBoard).catch(() => setBoard(null));
    api
      .openRequests()
      .then((all) => setRequests(all.filter((q) => q.run_id === runId)))
      .catch(() => undefined);
  }, [target.id, runId, mission]);

  useEffect(() => {
    load();
    if (!live) return;
    const timer = setInterval(load, 4000);
    return () => clearInterval(timer);
  }, [load, live]);

  useEffect(() => {
    if (!live) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [live]);

  if (!run)
    return (
      <EmptyState icon={Gauge} title="Nothing to monitor yet">
        Start a run. This page then shows its status, spend, agents, findings and coverage live.
      </EmptyState>
    );

  const started = run.started_at ?? run.created_at;
  const elapsed = (run.ended_at ? new Date(run.ended_at).getTime() : now) - new Date(started).getTime();
  const agents = flow?.agents ?? [];
  const paused = run.status === "paused"; // the agents keep their last status, but none of them works
  const working = paused ? [] : agents.filter((a) => a.status === "running" || a.status === "waiting");
  const idle = (status: string) => paused && (status === "running" || status === "waiting");
  const toolCalls = agents.reduce((n, a) => n + (a.tool_calls ?? 0), 0);
  const sev: SevCounts = { critical: 0, high: 0, medium: 0, low: 0, info: 0 };
  for (const f of findings ?? []) sev[f.severity] = (sev[f.severity] ?? 0) + 1;
  const total = findings?.length ?? run.finding_count ?? 0;
  const severe = sev.critical + sev.high;
  const verified = (findings ?? []).filter((f) => f.verification === "verified").length;
  const delta = previous ? total - (previous.finding_count ?? 0) : null;
  const cost = run.cost_usd ?? 0;
  const budget = run.budget_usd ?? 0;
  const latest = [...(findings ?? [])]
    .sort((a, b) => SEVERITIES.indexOf(a.severity) - SEVERITIES.indexOf(b.severity) || (b.timestamp ?? "").localeCompare(a.timestamp ?? ""))
    .slice(0, 8);
  const activity = [...agents]
    .filter((a) => a.last_message || a.current_tool)
    .sort((a, b) => (b.last_at ?? "").localeCompare(a.last_at ?? ""))
    .slice(0, 6);
  const sortedAgents = [...agents].sort((a, b) => {
    const rank = (s: string) => (s === "running" ? 0 : s === "waiting" ? 1 : 2);
    return rank(a.status) - rank(b.status) || (b.last_at ?? "").localeCompare(a.last_at ?? "");
  });
  const tasks = board?.counts;
  const taskTotal = tasks ? Object.entries(tasks).filter(([k]) => k !== "cancelled").reduce((n, [, v]) => n + v, 0) : 0;
  const taskDone = tasks ? (tasks.done ?? 0) + (tasks.partial ?? 0) : 0;

  return (
    <div className="space-y-4">
      {/* Run strip */}
      <section
        className={cx(
          "relative overflow-hidden rounded-xl border bg-panel px-5 py-4",
          paused ? "border-violet-500/40" : live ? "border-bolt/35" : "border-line",
        )}
        aria-label="Run status"
      >
        {live && !paused && <span aria-hidden className="senko-rail absolute inset-x-0 top-0 h-[2px]" />}
        <div className="flex flex-wrap items-center gap-x-8 gap-y-3">
          <div className="flex items-center gap-3">
            <span className={cx("h-2.5 w-2.5 rounded-full", paused ? "bg-violet-400" : live ? "bg-bolt senko-live" : run.status === "failed" ? "bg-red-500" : "bg-emerald-400")} />
            <div>
              <p className="senko-eyebrow text-slate-500">{paused ? "Paused run" : live ? "Monitoring live run" : "Latest run"}</p>
              <p className="flex items-center gap-2 font-display text-lg font-semibold text-white">
                {run.mode === "mission" ? "Mission" : run.mode === "blackboard" ? "Blackboard" : "Classic"} run
                <StatusPill status={run.status} />
              </p>
            </div>
          </div>
          <div>
            <p className="senko-eyebrow text-slate-500">{run.ended_at ? "Took" : "Elapsed"}</p>
            <p className="flex items-center gap-1.5 font-mono text-[15px] text-slate-100">
              <Timer className="h-3.5 w-3.5 text-slate-500" /> {duration(elapsed)}
            </p>
          </div>
          <div>
            <p className="senko-eyebrow text-slate-500">Started</p>
            <p className="font-mono text-[13px] text-slate-300">{new Date(started).toLocaleString()}</p>
          </div>
          <div className="min-w-[200px] flex-1 sm:max-w-sm">
            <div className="flex items-baseline justify-between">
              <p className="senko-eyebrow text-slate-500">Spend</p>
              <p className="font-mono text-[13px] text-slate-200">
                {formatUsd(cost)}
                <span className="text-slate-500"> {budget ? `of ${formatUsd(budget)}` : "· no limit"}</span>
              </p>
            </div>
            {budget ? <Meter value={cost} max={budget} /> : <div className="mt-2 h-1.5 rounded-full bg-white/[0.06]" />}
          </div>
          <div className="ml-auto flex flex-wrap gap-2">
            {paused && (
              <span className="inline-flex items-center gap-1 self-center text-xs text-violet-300">
                <Clock className="h-3.5 w-3.5" />
                Paused: {pauseText(run)}
              </span>
            )}
            <Button size="sm" kind="ghost" onClick={() => onOpenLog(run)}>
              <ScrollText className="h-4 w-4" /> Run log
            </Button>
            <Button size="sm" kind="ghost" onClick={() => onTab("flow")}>
              <Workflow className="h-4 w-4" /> Agent flow
            </Button>
          </div>
        </div>
        {run.error && (
          <p className="mt-3 flex items-start gap-2 rounded-lg border border-red-500/30 bg-red-500/[0.07] px-3 py-2 text-sm text-red-200">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
            <span className="max-h-48 min-w-0 flex-1 overflow-y-auto whitespace-pre-wrap [overflow-wrap:anywhere]">{run.error}</span>
          </p>
        )}
      </section>

      {/* Waiting for the operator */}
      {requests.length > 0 && (
        <section className="flex flex-wrap items-center gap-3 rounded-xl border border-amber-400/40 bg-amber-400/[0.07] px-4 py-3" role="alert">
          <MessageSquareWarning className="h-5 w-5 text-amber-300" />
          <div className="min-w-0 flex-1">
            <p className="text-sm font-semibold text-amber-100">
              {requests.length === 1 ? "An agent is waiting for your answer" : `${requests.length} questions are waiting for your answer`}
            </p>
            <p className="truncate text-sm text-amber-200/80">
              {requests[0].agent_name ? `${requests[0].agent_name}: ` : ""}
              {requests[0].question}
            </p>
          </div>
          <Button size="sm" onClick={() => onTab("thunderline")}>
            Answer
          </Button>
        </section>
      )}

      {/* KPIs */}
      <div className="grid grid-cols-2 gap-3 md:grid-cols-3 xl:grid-cols-6">
        <Kpi
          icon={Bug}
          label="Findings this run"
          value={findings ? total : "…"}
          tone={total ? "bolt" : "plain"}
          onClick={() => onTab("findings")}
          sub={delta === null ? "first run" : delta === 0 ? "same as last run" : `${delta > 0 ? "+" : ""}${delta} vs last run`}
        >
          {total > 0 && <SeverityStrip counts={sev} className="mt-2" />}
        </Kpi>
        <Kpi
          icon={AlertTriangle}
          label="Critical + High"
          value={findings ? severe : "…"}
          tone={severe ? "alert" : "plain"}
          sub={sev.critical ? `${sev.critical} critical` : severe ? "no critical" : "none so far"}
        />
        <Kpi
          icon={Activity}
          label="Agents working"
          value={flow ? `${working.length}/${agents.length}` : "…"}
          tone={working.length ? "bolt" : "plain"}
          onClick={() => onTab("live")}
          sub={paused ? "paused" : live ? (working.length ? "live now" : "between turns") : "run ended"}
        />
        <Kpi icon={Wrench} label="Tool calls" value={flow ? toolCalls.toLocaleString() : "…"} sub={`max turns ${run.max_turns}`} />
        <Kpi
          icon={ListChecks}
          label="Coverage"
          value={coverage?.ready && coverage.total ? `${Math.round((coverage.closed / coverage.total) * 100)}%` : "–"}
          onClick={() => onTab("coverage")}
          sub={coverage?.ready && coverage.total ? `${coverage.closed} of ${coverage.total} checks closed` : "no coverage recorded yet"}
        >
          {coverage?.ready && coverage.total > 0 && <Meter value={coverage.closed} max={coverage.total} warnAt={2} />}
        </Kpi>
        <Kpi
          icon={Cpu}
          label="Verified"
          value={findings ? verified : "…"}
          sub={total ? `${total - verified} not verified yet` : "nothing to verify"}
        />
      </div>

      <div className="grid gap-4 xl:grid-cols-12">
        {/* Agents */}
        <Card className="xl:col-span-7 3xl:col-span-8">
          <div className="mb-3 flex items-center justify-between gap-2">
            <h3 className="text-[15px] font-semibold text-slate-100">Agents</h3>
            <button onClick={() => onTab("live")} className="text-xs text-bolt hover:underline">
              Open Live agents
            </button>
          </div>
          {!flow ? (
            <Skeleton className="h-40 w-full" />
          ) : !agents.length ? (
            <EmptyState compact icon={Activity} title={live ? "Agents are starting" : "No agents recorded"}>
              {live ? "The first agent appears here in a few seconds." : "This run left no agent records."}
            </EmptyState>
          ) : (
            <div className="-mx-1 overflow-x-auto">
              <table className="w-full min-w-[520px] table-fixed text-sm">
                <colgroup>
                  <col className="w-[42%]" />
                  <col />
                  <col className="w-[52px]" />
                  <col className="w-[52px]" />
                  <col className="w-[84px]" />
                </colgroup>
                <thead className="senko-eyebrow text-left text-slate-500">
                  <tr>
                    <th className="px-1 pb-2 font-medium">Agent</th>
                    <th className="px-1 pb-2 font-medium">Doing now</th>
                    <th className="px-1 pb-2 text-right font-medium">Tools</th>
                    <th className="px-1 pb-2 text-right font-medium">Found</th>
                    <th className="px-1 pb-2 text-right font-medium">Last seen</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-line">
                  {sortedAgents.slice(0, 12).map((a) => {
                    const role = a.role ? roleStyle(a.role) : null;
                    return (
                      <tr key={a.id} className={cx(a.status !== "running" && a.status !== "waiting" && "opacity-70")}>
                        <td className="px-1 py-2 align-top">
                          <div className="flex items-center gap-2">
                            <span
                              className={cx("h-2 w-2 shrink-0 rounded-full", idle(a.status) ? "bg-violet-400" : AGENT_DOT[a.status] ?? "bg-slate-500")}
                              title={idle(a.status) ? "paused" : a.status}
                            />
                            <span className="min-w-0 truncate font-medium text-slate-100" title={a.name}>
                              {a.name}
                            </span>
                            {role && (
                              <span className="shrink-0 rounded border px-1.5 text-[10px] uppercase tracking-wide" style={{ color: role.hex, borderColor: `${role.hex}55` }}>
                                {role.label}
                              </span>
                            )}
                          </div>
                        </td>
                        <td className="px-1 py-2 align-top">
                          {a.current_tool && !paused ? (
                            <span className="block truncate font-mono text-[12px] text-bolt-bright">{a.current_tool}</span>
                          ) : (
                            <span className="text-xs text-slate-500">{idle(a.status) ? "paused" : a.status}</span>
                          )}
                          {(a.last_message || a.task) && <p className="truncate text-xs text-slate-400">{a.last_message || a.task}</p>}
                        </td>
                        <td className="px-1 py-2 text-right align-top font-mono text-[13px] text-slate-300">{a.tool_calls}</td>
                        <td className="px-1 py-2 text-right align-top font-mono text-[13px] text-slate-300">{a.finding_count || "–"}</td>
                        <td className="whitespace-nowrap px-1 py-2 text-right align-top text-xs text-slate-500">{ago(a.last_at, now)}</td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
              {agents.length > 12 && <p className="pt-2 text-xs text-slate-500">+{agents.length - 12} more in Live agents</p>}
            </div>
          )}
        </Card>

        {/* Findings */}
        <Card className="xl:col-span-5 3xl:col-span-4">
          <div className="mb-3 flex items-center justify-between gap-2">
            <h3 className="text-[15px] font-semibold text-slate-100">Worst findings</h3>
            <div className="flex items-center gap-2 text-xs text-slate-500">
              {SEVERITIES.filter((s) => sev[s]).map((s) => (
                <span key={s} className="inline-flex items-center gap-1">
                  <span className="h-2 w-2 rounded-full" style={{ background: SEV_COLOR[s] }} />
                  {sev[s]}
                </span>
              ))}
            </div>
          </div>
          {!findings ? (
            <Skeleton className="h-40 w-full" />
          ) : !latest.length ? (
            <EmptyState compact icon={Bug} title={live ? "Nothing reported yet" : "No findings"}>
              {live ? "Findings land here the moment an agent reports one." : "This run reported no vulnerabilities."}
            </EmptyState>
          ) : (
            <ul className="divide-y divide-line">
              {latest.map((f) => (
                <li key={f.id}>
                  <button onClick={() => onOpenFinding(f.run_id ?? run.id, f)} className="flex w-full items-center gap-3 py-2 text-left hover:text-white">
                    <SeverityBadge severity={f.severity} />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-sm text-slate-200">{f.title}</span>
                      {f.endpoint && <span className="block truncate font-mono text-[11px] text-slate-500">{f.endpoint}</span>}
                    </span>
                    {f.verification === "verified" && <span className="text-[11px] text-emerald-300">verified</span>}
                  </button>
                </li>
              ))}
              {total > latest.length && (
                <li className="pt-2">
                  <button onClick={() => onTab("findings")} className="text-xs text-bolt hover:underline">
                    See all {total} findings
                  </button>
                </li>
              )}
            </ul>
          )}
        </Card>

        {/* Activity */}
        <Card className="xl:col-span-7 3xl:col-span-8">
          <h3 className="mb-3 text-[15px] font-semibold text-slate-100">Latest activity</h3>
          {!activity.length ? (
            <EmptyState compact title="Quiet">{live ? "Waiting for the next agent turn." : "No activity recorded."}</EmptyState>
          ) : (
            <ol className="relative space-y-3 border-l border-line pl-4">
              {activity.map((a) => (
                <li key={a.id} className="relative">
                  <span
                    aria-hidden
                    className="absolute -left-[21px] top-1.5 h-2.5 w-2.5 rounded-full border-2 border-panel"
                    style={{ background: a.role ? roleStyle(a.role).hex : "#64748b" }}
                  />
                  <p className="text-xs text-slate-500">
                    <span className="font-medium text-slate-300">{a.name}</span> · {ago(a.last_at, now)}
                    {a.current_tool && <span className="font-mono text-bolt-bright"> · {a.current_tool}</span>}
                  </p>
                  {a.last_message && <p className="line-clamp-2 text-sm text-slate-300">{a.last_message}</p>}
                </li>
              ))}
            </ol>
          )}
        </Card>

        {/* Plan + coverage */}
        <Card className="space-y-4 xl:col-span-5 3xl:col-span-4">
          {mission && (
            <div>
              <div className="flex items-baseline justify-between">
                <h3 className="text-[15px] font-semibold text-slate-100">Mission plan</h3>
                <button onClick={() => onTab("board")} className="text-xs text-bolt hover:underline">
                  Open {TERMS.grid}
                </button>
              </div>
              {!board ? (
                <Skeleton className="mt-3 h-14 w-full" />
              ) : taskTotal ? (
                <>
                  <p className="mt-1 text-sm text-slate-400">
                    <span className="font-mono text-slate-100">{taskDone}</span> of {taskTotal} tasks done
                    {board.queue ? ` · ${board.queue.running}/${board.queue.slots} ${TERMS.strikers} busy` : ""}
                  </p>
                  <Meter value={taskDone} max={taskTotal} warnAt={2} />
                  <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-500">
                    {(["in_progress", "pending", "blocked", "partial"] as const)
                      .filter((k) => tasks?.[k])
                      .map((k) => (
                        <span key={k}>
                          {k.replace("_", " ")} <span className="font-mono text-slate-300">{tasks?.[k]}</span>
                        </span>
                      ))}
                  </div>
                </>
              ) : (
                <p className="mt-1 text-sm text-slate-500">No tasks planned yet.</p>
              )}
            </div>
          )}
          <div>
            <div className="flex items-baseline justify-between">
              <h3 className="text-[15px] font-semibold text-slate-100">Coverage</h3>
              <button onClick={() => onTab("coverage")} className="text-xs text-bolt hover:underline">
                Open Coverage
              </button>
            </div>
            {coverage?.ready && coverage.total ? (
              <>
                <div className="mt-3">
                  <CoverageBar coverage={coverage} compact />
                </div>
                <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-400">
                  {(Object.keys(OUTCOME_STYLE) as CoverageOutcome[])
                    .map((k) => [k, coverage.outcomes[k] ?? 0] as const)
                    .filter(([, n]) => n)
                    .map(([k, n]) => (
                      <span key={k} className="inline-flex items-center gap-1.5" title={OUTCOME_STYLE[k].hint}>
                        <span className="h-2 w-2 rounded-sm" style={{ background: OUTCOME_STYLE[k].color }} />
                        {OUTCOME_STYLE[k].label} <span className="font-mono text-slate-200">{n}</span>
                      </span>
                    ))}
                </div>
                <p className="mt-2 text-xs text-slate-500">
                  {coverage.risk_areas} risk areas · {coverage.open} still open{coverage.gaps.length ? ` · ${coverage.gaps.length} gaps` : ""}
                </p>
              </>
            ) : (
              <p className="mt-1 text-sm text-slate-500">{live ? "Agents record coverage as they test each area." : "This run recorded no coverage."}</p>
            )}
          </div>
          <div className="border-t border-line pt-3 text-xs text-slate-500">
            <span className="text-slate-400">Model</span> <span className="font-mono text-slate-300">{run.model || target.model || "profile default"}</span>
            {run.llm_profile && (
              <>
                {" "}
                · <span className="text-slate-400">Profile</span> <span className="text-slate-300">{run.llm_profile}</span>
              </>
            )}
          </div>
        </Card>
      </div>
    </div>
  );
}
