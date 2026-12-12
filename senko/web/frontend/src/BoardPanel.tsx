import { useCallback, useEffect, useMemo, useState } from "react";
import { ChevronDown, ChevronRight, FileText, Lightbulb, Plus, Search, Upload, X } from "lucide-react";
import { TERMS, roleStyle } from "./roles";
import { api, ApiError, importScan, type Board, type BoardArtifact, type BoardDecision, type BoardEvent, type BoardSearch, type BoardTask, type Hypothesis } from "./api";
import { SeverityBadge } from "./charts";
import GridFindings, { sentinelBusy } from "./GridFindings";
import QueuePanel from "./QueuePanel";
import { Button, Card, ErrorBox, StatusPill, cx, inputClass } from "./ui";

// The Blackboard of a blackboard-mode run: what Main and the Planner decided (7B),
// tasks with their handoffs, facts, findings and the raw worker logs (7A).
// A fuller board view comes in STEP 7D.

const ROLES = ["recon", "mapping", "vuln", "exploit", "verify", "general"];

export default function BoardPanel({ runId, roles }: { runId: string; roles?: string[] }) {
  const [board, setBoard] = useState<Board | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [openTask, setOpenTask] = useState<string | null>(null);
  const [artifact, setArtifact] = useState<BoardArtifact | null>(null);
  const [adding, setAdding] = useState(false);

  const load = useCallback(() => {
    api
      .board(runId)
      .then((b) => {
        setBoard(b);
        setError(null);
      })
      .catch((e) => setError(e instanceof ApiError ? e.message : String(e)));
  }, [runId]);

  // Keep polling while the run or one of its on-demand Sentinels works.
  const active = !!board?.active || !!board?.findings.some(sentinelBusy);
  useEffect(() => {
    load();
    if (board && !active) return;
    const timer = setInterval(load, 3000);
    return () => clearInterval(timer);
  }, [load, active, board === null]); // eslint-disable-line react-hooks/exhaustive-deps

  const handoffs = useMemo(() => new Map((board?.handoffs ?? []).map((h) => [h.task_id, h])), [board]);
  const artifacts = useMemo(() => new Map((board?.artifacts ?? []).map((a) => [a.id, a])), [board]);
  const titles = useMemo(() => new Map((board?.tasks ?? []).map((t) => [t.id, t.title])), [board]);

  if (!board) return error ? <ErrorBox message={error} /> : <Card className="text-sm text-slate-500">Loading the {TERMS.grid}…</Card>;
  const c = board.counts;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-xl border border-line bg-panel px-4 py-3 text-sm">
        <StatusPill status={board.run_status} />
        <span className="font-mono text-xs text-slate-500">run {board.run_id.slice(4)}</span>
        <span className="text-slate-300">
          <b className="text-white">{board.tasks.length}</b> tasks
          {c.in_progress > 0 && <span className="text-bolt-bright"> ({c.in_progress} working)</span>}
        </span>
        <span className="text-slate-400">
          {c.done} done · {c.partial} partial · {c.blocked} blocked · {c.pending} pending
        </span>
        <span className="text-slate-300"><b className="text-white">{board.facts.length}</b> facts</span>
        <span className="text-slate-300"><b className="text-white">{board.findings.length}</b> findings</span>
        <span className="text-slate-300"><b className="text-white">{board.turns_used}</b> turns used</span>
        <ImportScan runId={runId} onDone={load} />
        {board.active && board.mode !== "mission" && (
          <Button kind="ghost" onClick={() => setAdding((v) => !v)}>
            <Plus className="h-3.5 w-3.5" /> Add task
          </Button>
        )}
      </div>
      <ErrorBox message={error} />
      {adding && (
        <AddTask
          runId={runId}
          roles={roles?.length ? roles : ROLES}
          tasks={board.tasks}
          onDone={() => {
            setAdding(false);
            load();
          }}
        />
      )}

      {board.queue && <QueuePanel runId={runId} queue={board.queue} active={!!board.active} onChange={load} />}

      {(board.hypotheses?.length ?? 0) > 0 && <Hypotheses items={board.hypotheses ?? []} titles={titles} />}

      <MissionLog runId={runId} events={board.events ?? []} decisions={board.decisions ?? []} active={!!board.active} onAnswered={load} />

      <section className="space-y-2">
        <h3 className="text-sm font-semibold uppercase tracking-wide text-slate-400">Tasks</h3>
        <div className="overflow-hidden rounded-xl border border-line">
          {board.tasks.map((t) => {
            const h = handoffs.get(t.id);
            const isOpen = openTask === t.id;
            return (
              <div key={t.id} className="border-b border-line bg-panel last:border-b-0">
                <button
                  onClick={() => setOpenTask(isOpen ? null : t.id)}
                  className="flex w-full items-center gap-3 px-4 py-2.5 text-left hover:bg-white/[0.03]"
                >
                  {isOpen ? <ChevronDown className="h-4 w-4 text-slate-500" /> : <ChevronRight className="h-4 w-4 text-slate-500" />}
                  <StatusPill status={t.status} />
                  <span className="w-16 shrink-0 text-xs uppercase text-slate-500">{t.role}</span>
                  <span className="min-w-0 flex-1 truncate text-sm text-slate-100">{t.title}</span>
                  {h && <span className="hidden max-w-[35%] truncate text-xs text-slate-500 md:block">{h.summary}</span>}
                  <span className="shrink-0 font-mono text-xs text-slate-500">
                    {t.status === "pending" ? `${t.turn_budget} turns` : `${t.turns_used}/${t.turn_budget}`}
                  </span>
                </button>
                {isOpen && (
                  <div className="space-y-3 border-t border-line bg-black/20 px-4 py-3 text-sm">
                    <Detail label="Objective">
                      <p className="whitespace-pre-wrap text-slate-200">{t.objective}</p>
                    </Detail>
                    {t.prerequisites.length > 0 && (
                      <Detail label="After">{t.prerequisites.map((p) => titles.get(p) ?? p).join(", ")}</Detail>
                    )}
                    {t.note && <Detail label="Note">{t.note}</Detail>}
                    <p className="text-xs text-slate-500">
                      {t.id} · by {t.created_by}
                      {t.cost_usd ? ` · $${t.cost_usd.toFixed(2)}` : ""}
                      {t.started_at ? ` · started ${new Date(t.started_at).toLocaleTimeString()}` : ""}
                      {t.ended_at ? ` · ended ${new Date(t.ended_at).toLocaleTimeString()}` : ""}
                    </p>
                    {h ? (
                      <div className="rounded-lg border border-line bg-panel p-3">
                        <div className="mb-2 flex items-center gap-2">
                          <span className="text-xs font-semibold uppercase tracking-wide text-bolt">{TERMS.relay}</span>
                          <StatusPill status={h.status} />
                          {h.source === "auto" && <span className="text-xs text-amber-300">written by Senko (the {roleStyle(t.role === "verify" ? "verifier" : "worker").label} left none)</span>}
                        </div>
                        <p className="whitespace-pre-wrap text-slate-200">{h.summary}</p>
                        {h.blocker && <Detail label="Blocker"><span className="text-red-300">{h.blocker}</span></Detail>}
                        {h.tried.length > 0 && <List label="Tried" items={h.tried} />}
                        {h.next_steps.length > 0 && <List label="Next steps" items={h.next_steps} />}
                        {h.artifact_ids.length > 0 && (
                          <div className="mt-2 flex flex-wrap gap-2">
                            {h.artifact_ids.map((id) => {
                              const a = artifacts.get(id);
                              return a ? (
                                <Button key={id} kind="ghost" onClick={() => setArtifact(a)}>
                                  <FileText className="h-3.5 w-3.5" /> {a.kind === "transcript" ? "Transcript" : "Engine log"}
                                </Button>
                              ) : null;
                            })}
                          </div>
                        )}
                      </div>
                    ) : (
                      t.status === "pending" && (
                        <Button kind="ghost" onClick={() => api.cancelBoardTask(runId, t.id).then(load).catch((e) => setError(String(e.message ?? e)))}>
                          <X className="h-3.5 w-3.5" /> Cancel task
                        </Button>
                      )
                    )}
                    {t.status === "in_progress" && (
                      <Button kind="danger" onClick={() => api.cancelBoardTask(runId, t.id).then(load).catch((e) => setError(String(e.message ?? e)))}>
                        <X className="h-3.5 w-3.5" /> Stop this {roleStyle("worker").label}
                      </Button>
                    )}
                  </div>
                )}
              </div>
            );
          })}
          {!board.tasks.length && <p className="bg-panel px-4 py-3 text-sm text-slate-500">No tasks yet.</p>}
        </div>
      </section>

      <GridFindings runId={runId} board={board} onChanged={load} />

      <div className="grid gap-4">
        <section className="space-y-2">
          <h3 className="text-sm font-semibold uppercase tracking-wide text-slate-400">Facts</h3>
          <div className="max-h-96 overflow-auto rounded-xl border border-line">
            {board.facts.map((f) => (
              <div key={f.id} className="flex items-start gap-2 border-b border-line bg-panel px-3 py-2 text-sm last:border-b-0" title={f.detail ?? ""}>
                <span className="w-20 shrink-0 text-xs uppercase text-bolt">{f.kind}</span>
                <span className="min-w-0 flex-1 break-all text-slate-200">{f.value}</span>
                {f.seen > 1 && <span className="text-xs text-slate-500">×{f.seen}</span>}
              </div>
            ))}
            {!board.facts.length && <p className="bg-panel px-3 py-2 text-sm text-slate-500">None yet.</p>}
          </div>
        </section>
      </div>

      <SearchBox runId={runId} onOpen={(id) => setArtifact(artifacts.get(id) ?? null)} />
      {artifact && <ArtifactDrawer runId={runId} artifact={artifact} onClose={() => setArtifact(null)} />}
    </div>
  );
}

function MissionLog({
  runId,
  events,
  decisions,
  active,
  onAnswered,
}: {
  runId: string;
  events: BoardEvent[];
  decisions: BoardDecision[];
  active: boolean;
  onAnswered: () => void;
}) {
  const [report, setReport] = useState<string | null>(null);
  const [openReport, setOpenReport] = useState(false);
  const hasReport = events.some((e) => e.kind === "report");
  useEffect(() => {
    if (!hasReport) return;
    api
      .runReport(runId)
      .then((r) => setReport(r.markdown || null))
      .catch(() => setReport(null));
  }, [runId, hasReport]);
  const open = decisions.filter((d) => d.status === "pending" || d.status === "main");
  const cost = events.reduce((sum, e) => sum + (e.cost_usd ?? 0), 0);
  // Main's stack also carries the operator's answers (they answer Main's questions).
  const mainEvents = events.filter((e) => e.actor !== "planner");
  const plannerEvents = events.filter((e) => e.actor === "planner");
  if (!events.length && !open.length) return null;
  return (
    <section className="space-y-2">
      <h3 className="flex items-center gap-3 text-sm font-semibold uppercase tracking-wide text-slate-400">
        {roleStyle("main").label} and {roleStyle("planner").label}
        {cost > 0 && <span className="font-mono text-xs normal-case text-slate-500">${cost.toFixed(3)} on planning</span>}
        {report && (
          <Button kind="ghost" onClick={() => setOpenReport((v) => !v)}>
            <FileText className="h-3.5 w-3.5" /> {openReport ? "Hide report" : "Final report"}
          </Button>
        )}
      </h3>
      {open.map((d) => (
        <DecisionCard key={d.id} runId={runId} decision={d} active={active} onAnswered={onAnswered} />
      ))}
      {openReport && report && (
        <pre className="max-h-[32rem] overflow-auto whitespace-pre-wrap rounded-xl border border-line bg-black/40 p-4 text-sm text-slate-200">{report}</pre>
      )}
      <div className="grid gap-4 lg:grid-cols-2">
        <LogStack role="main" events={mainEvents} />
        <LogStack role="planner" events={plannerEvents} />
      </div>
    </section>
  );
}

/** A role's log as a stack of cards: the newest on top, older ones peeking behind; click to open all. */
function LogStack({ role, events }: { role: string; events: BoardEvent[] }) {
  const [open, setOpen] = useState(false);
  const style = roleStyle(role);
  const Icon = style.icon;
  const newest = [...events].reverse();
  if (!newest.length) {
    return (
      <div className={cx("rounded-xl border bg-panel px-4 py-3 text-sm text-slate-500", style.border)}>
        <span className={cx("font-semibold uppercase", style.text)}>{style.label}</span> has not spoken yet.
      </div>
    );
  }
  const top = newest[0];
  // Strikers' entries (e.g. a saved tool) sit in Nexus's stack: label them by who wrote them.
  const topStyle = top.actor === role ? style : roleStyle(top.actor);
  const TopIcon = topStyle.icon;
  const behind = Math.min(newest.length - 1, 2);
  return (
    <div className="space-y-2">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="relative block w-full text-left"
        style={{ paddingBottom: open ? 0 : behind * 6 }}
        title={open ? "Close the stack" : `Open all ${newest.length} entries`}
      >
        {!open &&
          Array.from({ length: behind }, (_, i) => (
            <span
              key={i}
              aria-hidden
              className={cx("absolute inset-x-0 rounded-xl border bg-panel", style.border)}
              style={{ top: (i + 1) * 6, bottom: -(i + 1) * 0, left: (i + 1) * 8, right: (i + 1) * 8, zIndex: 2 - i, opacity: 0.6 - i * 0.2 }}
            />
          ))}
        <div className={cx("relative z-10 rounded-xl border bg-panel px-4 py-3 shadow-lg shadow-black/40", style.border)}>
          <div className="mb-1 flex items-center gap-2 text-xs">
            <TopIcon className={cx("h-4 w-4", topStyle.text)} />
            <span className={cx("font-semibold uppercase", topStyle.text)}>{topStyle.label}</span>
            <span className="text-slate-500">{top.kind}</span>
            <span className="ml-auto font-mono text-slate-500">{new Date(top.created_at).toLocaleTimeString()}</span>
            <span className="text-slate-500">{newest.length > 1 ? `${newest.length} entries` : ""}</span>
            {open ? <ChevronDown className="h-4 w-4 text-slate-500" /> : <ChevronRight className="h-4 w-4 text-slate-500" />}
          </div>
          <p className={cx("whitespace-pre-wrap text-sm text-slate-100", !open && "line-clamp-3")}>{top.summary}</p>
        </div>
      </button>
      {open && (
        <div className={cx("max-h-[28rem] overflow-auto rounded-xl border", style.border)}>
          {newest.slice(1).map((e) => {
            const actor = roleStyle(e.actor);
            return (
              <div key={e.id} className="border-b border-line bg-panel px-4 py-2 text-sm last:border-b-0">
                <div className="mb-0.5 flex items-center gap-2 text-xs text-slate-500">
                  {e.actor !== role && <span className={cx("font-semibold uppercase", actor.text)}>{actor.label}</span>}
                  <span>{e.kind}</span>
                  {e.cost_usd ? <span className="font-mono">${e.cost_usd.toFixed(3)}</span> : null}
                  <span className="ml-auto font-mono">{new Date(e.created_at).toLocaleTimeString()}</span>
                </div>
                <p className="whitespace-pre-wrap text-slate-200">{e.summary}</p>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}

function DecisionCard({
  runId,
  decision,
  active,
  onAnswered,
}: {
  runId: string;
  decision: BoardDecision;
  active: boolean;
  onAnswered: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const pick = async (option: string) => {
    setBusy(true);
    setError(null);
    try {
      const r = await api.answerRequest(runId, decision.id, option);
      if (r.status === "rejected") setError(r.error ?? "The question is closed.");
      onAnswered();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Card className="space-y-3 border-amber-400/40">
      <p className="text-xs uppercase tracking-wide text-amber-200">
        {decision.status === "main" ? `${roleStyle("main").label} is looking at this` : `${roleStyle("main").label} asks you`}
      </p>
      <p className="whitespace-pre-wrap text-sm text-slate-100">{decision.question}</p>
      {decision.status === "pending" && active && (
        <div className="flex flex-wrap gap-2">
          {decision.options.map((o) => (
            <Button key={o} kind={o === decision.default_option ? "ghost" : "primary"} disabled={busy} onClick={() => void pick(o)}>
              {o}
            </Button>
          ))}
        </div>
      )}
      <p className="text-xs text-slate-500">
        No answer by {new Date(decision.expires_at).toLocaleTimeString()}: {decision.default_option}
      </p>
      <ErrorBox message={error} />
    </Card>
  );
}

function Detail({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="mt-1">
      <span className="text-xs font-semibold uppercase tracking-wide text-slate-500">{label}: </span>
      <span className="text-slate-300">{children}</span>
    </div>
  );
}

function List({ label, items }: { label: string; items: string[] }) {
  return (
    <div className="mt-2">
      <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">{label}</p>
      <ul className="ml-4 list-disc text-slate-300">
        {items.map((x, i) => (
          <li key={i}>{x}</li>
        ))}
      </ul>
    </div>
  );
}

function AddTask({ runId, roles, tasks, onDone }: { runId: string; roles: string[]; tasks: BoardTask[]; onDone: () => void }) {
  const [title, setTitle] = useState("");
  const [objective, setObjective] = useState("");
  const [role, setRole] = useState("vuln");
  const [after, setAfter] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  return (
    <Card className="space-y-3">
      <p className="text-sm text-slate-400">A task you add runs as soon as a {roleStyle("worker").label} slot is free (and its prerequisite has ended).</p>
      <div className="grid gap-3 md:grid-cols-[1fr_10rem_14rem]">
        <input className={inputClass} placeholder="Title, e.g. Test SQL injection on /bank/doTransfer" value={title} onChange={(e) => setTitle(e.target.value)} />
        <select className={inputClass} value={role} onChange={(e) => setRole(e.target.value)}>
          {roles.map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
        </select>
        <select className={inputClass} value={after} onChange={(e) => setAfter(e.target.value)} title="Start only after this task ends">
          <option value="">No prerequisite</option>
          {tasks.map((t) => (
            <option key={t.id} value={t.id}>
              After: {t.title.slice(0, 40)}
            </option>
          ))}
        </select>
      </div>
      <textarea className={inputClass + " h-24"} placeholder={`Objective: what the ${roleStyle("worker").label} should do and report`} value={objective} onChange={(e) => setObjective(e.target.value)} />
      <ErrorBox message={error} />
      <div className="flex gap-2">
        <Button
          disabled={busy || !title.trim() || !objective.trim()}
          onClick={async () => {
            setBusy(true);
            try {
              await api.addBoardTask(runId, { title, objective, role, prerequisites: after ? [after] : [] });
              onDone();
            } catch (e) {
              setError(e instanceof ApiError ? e.message : String(e));
            } finally {
              setBusy(false);
            }
          }}
        >
          <Plus className="h-4 w-4" /> Add task
        </Button>
      </div>
    </Card>
  );
}

function SearchBox({ runId, onOpen }: { runId: string; onOpen: (artifactId: string) => void }) {
  const [q, setQ] = useState("");
  const [result, setResult] = useState<BoardSearch | null>(null);
  const [error, setError] = useState<string | null>(null);
  const run = () =>
    api
      .searchBoard(runId, q)
      .then(setResult)
      .catch((e) => setError(e instanceof ApiError ? e.message : String(e)));
  return (
    <section className="space-y-2">
      <h3 className="text-sm font-semibold uppercase tracking-wide text-slate-400">Search the {TERMS.grid} and {roleStyle("worker").label} logs</h3>
      <form
        className="flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          if (q.trim()) void run();
        }}
      >
        <input className={inputClass} value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. doTransfer, session cookie, Tomcat" />
        <Button type="submit" disabled={!q.trim()}>
          <Search className="h-4 w-4" /> Search
        </Button>
      </form>
      <ErrorBox message={error} />
      {result && (
        <div className="space-y-1 text-sm">
          {result.facts.map((f) => (
            <p key={f.id} className="text-slate-300">
              <span className="text-xs uppercase text-bolt">{f.kind}</span> {f.value}
            </p>
          ))}
          {result.findings.map((f) => (
            <p key={f.id} className="text-slate-300">
              <span className="text-xs uppercase text-red-300">{f.status}</span> {f.title}
            </p>
          ))}
          {result.logs.map((l) => (
            <button key={l.id} onClick={() => onOpen(l.id)} className="block w-full rounded-md border border-line bg-panel px-3 py-2 text-left hover:border-bolt/60">
              <p className="text-xs text-slate-500">{l.title}</p>
              <p className="whitespace-pre-wrap break-all font-mono text-xs text-slate-300">{l.snippet}</p>
            </button>
          ))}
          {!result.facts.length && !result.findings.length && !result.logs.length && <p className="text-slate-500">Nothing found.</p>}
        </div>
      )}
    </section>
  );
}

function ArtifactDrawer({ runId, artifact, onClose }: { runId: string; artifact: BoardArtifact; onClose: () => void }) {
  const [content, setContent] = useState<{ content: string; truncated: boolean } | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.boardArtifact(runId, artifact.id).then(setContent).catch((e) => setError(String(e.message ?? e)));
  }, [runId, artifact.id]);
  return (
    <div className="senko-overlay fixed inset-0 z-40 flex justify-end bg-black/60" onClick={onClose}>
      <div className={cx("flex h-full w-full max-w-4xl flex-col border-l border-line bg-ink")} onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center gap-3 border-b border-line px-5 py-3">
          <FileText className="h-4 w-4 text-bolt" />
          <span className="min-w-0 flex-1 truncate text-sm text-white">{artifact.title}</span>
          <span className="font-mono text-xs text-slate-500">{artifact.id}</span>
          <button onClick={onClose} className="text-slate-400 hover:text-white" aria-label="Close">
            <X className="h-5 w-5" />
          </button>
        </div>
        <ErrorBox message={error} />
        <pre className="flex-1 overflow-auto whitespace-pre-wrap break-all p-5 font-mono text-xs text-slate-300">
          {content ? (content.truncated ? "… (start cut)\n" : "") + content.content : "Loading…"}
        </pre>
      </div>
    </div>
  );
}

const HYPOTHESIS_STYLE: Record<Hypothesis["status"], string> = {
  open: "border-bolt/40 text-bolt-bright",
  confirmed: "border-rose-400/50 text-rose-300",
  refuted: "border-slate-500/50 text-slate-400",
  abandoned: "border-slate-600/50 text-slate-500",
};

/** Cortex's hypothesis ledger (v0.9.0g): what it suspects, and why each closed one closed. */
function Hypotheses({ items, titles }: { items: Hypothesis[]; titles: Map<string, string> }) {
  const [showClosed, setShowClosed] = useState(false);
  const open = items.filter((h) => h.status === "open");
  const closed = items.filter((h) => h.status !== "open");
  const shown = showClosed ? [...open, ...closed] : open;
  return (
    <section className="space-y-2">
      <div className="flex items-center gap-3">
        <h3 className="flex items-center gap-1.5 text-sm font-semibold uppercase tracking-wide text-slate-400">
          <Lightbulb className="h-4 w-4" /> Hypotheses
        </h3>
        <span className="text-xs text-slate-500">
          {open.length} open · {closed.length} closed
        </span>
        {closed.length > 0 && (
          <button className="text-xs text-bolt-bright hover:underline" onClick={() => setShowClosed((v) => !v)}>
            {showClosed ? "Hide closed" : "Show closed"}
          </button>
        )}
      </div>
      <div className="overflow-hidden rounded-xl border border-line">
        {shown.length === 0 && <p className="bg-panel px-4 py-2.5 text-sm text-slate-500">No open hypotheses.</p>}
        {shown.map((h) => (
          <div key={h.id} className="space-y-1 border-b border-line bg-panel px-4 py-2.5 text-sm last:border-b-0">
            <div className="flex items-center gap-2">
              <span className={cx("rounded border px-1.5 py-0.5 text-[10px] uppercase", HYPOTHESIS_STYLE[h.status])}>{h.status}</span>
              <span className="min-w-0 flex-1 text-slate-100">{h.title}</span>
              {h.reopened > 0 && <span className="text-xs text-amber-300">reopened ×{h.reopened}</span>}
            </div>
            {h.rationale && <p className="text-xs text-slate-400">{h.rationale}</p>}
            {h.reason && <p className="text-xs text-slate-300">Why {h.status}: {h.reason}</p>}
            {h.task_ids.length > 0 && (
              <p className="text-xs text-slate-500">Tasks: {h.task_ids.map((t) => titles.get(t) ?? t).join(", ")}</p>
            )}
          </div>
        ))}
      </div>
    </section>
  );
}

/** Operator: import an nmap / nuclei / httpx / ffuf output file as Grid facts and leads, no LLM. */
function ImportScan({ runId, onDone }: { runId: string; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  return (
    <label
      className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg px-2.5 py-1 text-xs text-slate-300 hover:bg-white/[0.05]"
      title="nmap XML (-oX), nuclei JSONL (-jsonl), httpx JSON (-json) or ffuf JSON (-of json), up to 8 MB. Becomes facts and unverified leads without any model call."
    >
      <Upload className="h-3.5 w-3.5" />
      {busy ? "Importing…" : note ?? "Import scan"}
      <input
        type="file"
        className="hidden"
        accept=".xml,.json,.jsonl,.txt"
        disabled={busy}
        onChange={(e) => {
          const file = e.target.files?.[0];
          e.target.value = "";
          if (!file) return;
          setBusy(true);
          importScan(runId, file)
            .then((r) => {
              setNote(`${r.kind}: +${r.facts} facts, ${r.leads} leads`);
              onDone();
            })
            .catch((err) => setNote(err instanceof ApiError ? err.message : String(err)))
            .finally(() => setBusy(false));
        }}
      />
    </label>
  );
}
