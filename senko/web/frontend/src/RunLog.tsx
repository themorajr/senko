import { useCallback, useEffect, useRef, useState } from "react";
import { ScrollText, X } from "lucide-react";
import { api, type LogEvent, type Run, type RunLog } from "./api";
import { EventRow } from "./LivePanel";
import { ErrorBox, StatusPill, inputClass } from "./ui";

const KEEP = 1500;

/** Everything a run's agents said and did, in order, following live while it runs. */
export default function RunLogDrawer({ run, onClose }: { run: Run; onClose: () => void }) {
  const [log, setLog] = useState<RunLog | null>(null);
  const [events, setEvents] = useState<LogEvent[]>([]);
  const [agent, setAgent] = useState("");
  const [follow, setFollow] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const kept = useRef<LogEvent[]>([]);
  const bottom = useRef<HTMLDivElement>(null);

  const poll = useCallback(async () => {
    const cur = kept.current;
    // Re-read from the oldest tool call still running, so its result shows up when it lands.
    const running = cur.filter((e) => e.kind === "tool" && e.status === "running").map((e) => e.seq);
    const after = running.length ? Math.min(...running) - 1 : cur.length ? cur[cur.length - 1].seq : 0;
    try {
      const res = await api.runLog(run.id, after);
      const merged = new Map(cur.filter((e) => e.seq <= after).map((e) => [e.seq, e] as const));
      for (const e of res.events) merged.set(e.seq, e);
      const next = [...merged.values()].sort((a, b) => a.seq - b.seq).slice(-KEEP);
      kept.current = next;
      setEvents(next);
      setLog(res);
      setError(null);
    } catch (e) {
      setError(String((e as Error).message ?? e));
    }
  }, [run.id]);

  const active = log?.active ?? true;
  useEffect(() => {
    void poll();
    if (!active) return;
    const timer = setInterval(poll, 2500);
    return () => clearInterval(timer);
  }, [poll, active]);

  const shown = agent ? events.filter((e) => e.agent_id === agent) : events;
  useEffect(() => {
    if (follow) bottom.current?.scrollIntoView({ block: "end" });
  }, [shown.length, follow]);

  return (
    <div className="senko-overlay fixed inset-0 z-50 flex justify-end bg-black/60" onClick={onClose}>
      <aside className="flex h-full w-full max-w-3xl flex-col border-l border-line bg-ink" onClick={(e) => e.stopPropagation()}>
        <header className="space-y-3 border-b border-line p-5">
          <div className="flex items-center gap-3">
            <ScrollText className="h-5 w-5 text-bolt" />
            <h2 className="min-w-0 flex-1 truncate text-lg font-semibold text-white">Run log · {run.run_name ?? run.id}</h2>
            <StatusPill status={log?.run_status ?? run.status} />
            <button onClick={onClose} className="rounded p-1 text-slate-400 hover:bg-white/5 hover:text-white" aria-label="Close">
              <X className="h-5 w-5" />
            </button>
          </div>
          <div className="flex flex-wrap items-center gap-3 text-xs text-slate-400">
            <select className={inputClass + " w-56 py-1.5 text-xs"} value={agent} onChange={(e) => setAgent(e.target.value)}>
              <option value="">All agents ({log?.agents.length ?? 0})</option>
              {log?.agents.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.name} · {a.status}
                </option>
              ))}
            </select>
            <label className="inline-flex cursor-pointer items-center gap-1.5">
              <input type="checkbox" className="accent-[#1fb6ff]" checked={follow} onChange={(e) => setFollow(e.target.checked)} />
              Follow
            </label>
            <span>
              {run.model}
              {run.llm_profile ? ` · ${run.llm_profile}` : ""} · {shown.length} entries
              {log?.truncated ? " (older entries hidden)" : ""}
            </span>
            {active && (
              <span className="inline-flex items-center gap-1 text-bolt-bright">
                <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-bolt" /> live
              </span>
            )}
          </div>
        </header>
        <div className="flex-1 space-y-2 overflow-y-auto p-5">
          <ErrorBox message={error} />
          {log?.error && (
            <pre className="whitespace-pre-wrap rounded-md bg-red-500/5 p-3 font-mono text-xs text-red-300">{log.error}</pre>
          )}
          {log && !events.length && (
            <p className="text-sm text-slate-500">{log.active ? "Waiting for the agents to start…" : "This run left no agent activity."}</p>
          )}
          {shown.map((e) => (
            <EventRow key={`${e.seq}-${e.status ?? ""}`} event={e} who={agent ? undefined : e.agent_name} />
          ))}
          {log?.engine_log && (
            <details className="rounded-lg border border-line text-xs">
              <summary className="cursor-pointer px-3 py-2 text-slate-400">Engine output (last lines)</summary>
              <pre className="max-h-80 overflow-auto whitespace-pre-wrap break-all border-t border-line p-3 font-mono text-[11px] text-slate-400">
                {log.engine_log}
              </pre>
            </details>
          )}
          <div ref={bottom} />
        </div>
      </aside>
    </div>
  );
}
