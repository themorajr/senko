import { useEffect, useMemo, useRef, useState } from "react";
import { Bot, ChevronRight, Send, User, Wrench } from "lucide-react";
import { api, ApiError, type AgentEvent, type Flow, type LiveAgent, type Steering } from "./api";
import { roleStyle } from "./roles";
import { Button, Card, ErrorBox, cx, inputClass } from "./ui";

/** Mission runs: the agent's role (Nexus, Cortex, Striker, Sentinel) as a small badge. */
function RoleBadge({ role }: { role: string }) {
  const style = roleStyle(role);
  const Icon = style.icon;
  return (
    <span className={cx("inline-flex shrink-0 items-center gap-1 rounded border px-1 text-[10px] uppercase", style.text, style.border)}>
      <Icon className="h-3 w-3" />
      {style.label}
    </span>
  );
}

const DOT: Record<string, string> = {
  running: "bg-bolt animate-pulse",
  waiting: "bg-amber-300",
  completed: "bg-emerald-400",
  stopped: "bg-slate-400",
  failed: "bg-red-400",
  crashed: "bg-red-400",
  budget_paused: "bg-amber-300",
};

const LIVE = new Set(["running", "waiting", "budget_paused"]);

function ordered(agents: LiveAgent[]): { agent: LiveAgent; depth: number }[] {
  const kids = new Map<string | null, LiveAgent[]>();
  const ids = new Set(agents.map((a) => a.id));
  for (const a of agents) {
    const p = a.parent_id && ids.has(a.parent_id) ? a.parent_id : null;
    kids.set(p, [...(kids.get(p) ?? []), a]);
  }
  const out: { agent: LiveAgent; depth: number }[] = [];
  const walk = (p: string | null, depth: number) => {
    for (const a of kids.get(p) ?? []) {
      out.push({ agent: a, depth });
      walk(a.id, depth + 1);
    }
  };
  walk(null, 0);
  return out;
}

function time(at: string | null | undefined) {
  return at ? new Date(at).toLocaleTimeString() : "";
}

export default function LivePanel({
  flow,
  agentId,
  onSelectAgent,
  onSteered,
}: {
  flow: Flow;
  agentId: string | null;
  onSelectAgent: (id: string) => void;
  onSteered: () => void;
}) {
  const rows = useMemo(() => ordered(flow.agents), [flow.agents]);
  const selected = flow.agents.find((a) => a.id === agentId) ?? rows[0]?.agent ?? null;
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [truncated, setTruncated] = useState(false);
  const scroller = useRef<HTMLDivElement>(null);
  const runId = flow.run_id;
  const active = !!flow.active;

  useEffect(() => {
    if (!runId || !selected) return;
    let stop = false;
    const load = () =>
      api
        .agentEvents(runId, selected.id)
        .then((r) => {
          if (stop) return;
          setEvents(r.events);
          setTruncated(r.truncated);
        })
        .catch(() => undefined);
    setEvents([]);
    load();
    if (!active) return () => void (stop = true);
    const timer = setInterval(load, 2500);
    return () => {
      stop = true;
      clearInterval(timer);
    };
  }, [runId, selected?.id, active]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const box = scroller.current;
    if (box) box.scrollTop = box.scrollHeight;
  }, [events.length]);

  if (!flow.agents.length) {
    return (
      <Card className="text-sm text-slate-500">
        {active ? "Waiting for the first agent to start…" : "This run left no agent activity."}
      </Card>
    );
  }

  return (
    <div className="grid flex-1 content-start gap-4 lg:min-h-0 lg:content-normal lg:grid-cols-[300px_1fr] lg:grid-rows-[minmax(320px,1fr)] 2xl:grid-cols-[360px_1fr]">
      <div className="max-h-64 space-y-1 overflow-y-auto rounded-xl border border-line bg-panel p-2 lg:max-h-none">
        {rows.map(({ agent, depth }) => (
          <button
            key={agent.id}
            onClick={() => onSelectAgent(agent.id)}
            className={cx(
              "flex w-full items-start gap-2 rounded-lg px-2 py-2 text-left hover:bg-white/[0.04]",
              selected?.id === agent.id && "bg-bolt/10 ring-1 ring-bolt/40"
            )}
            style={{ paddingLeft: 8 + depth * 14 }}
          >
            {depth > 0 && <ChevronRight className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-600" />}
            <span className={cx("mt-1.5 h-2 w-2 shrink-0 rounded-full", DOT[agent.status] ?? "bg-slate-500")} />
            <span className="min-w-0 flex-1">
              <span className="flex items-center gap-1.5 truncate text-sm text-slate-100">
                {agent.role && <RoleBadge role={agent.role} />}
                <span className="truncate">{agent.name}</span>
              </span>
              <span className="block truncate text-xs text-slate-500">
                {agent.status}
                {agent.current_tool && LIVE.has(agent.status) ? ` · ${agent.current_tool}` : ` · ${agent.tool_calls} tools`}
                {agent.finding_count > 0 && ` · ${agent.finding_count} vuln`}
              </span>
            </span>
          </button>
        ))}
      </div>

      {selected && (
        <div className="flex min-h-0 min-w-0 flex-col rounded-xl border border-line bg-panel max-lg:h-[75dvh]">
          <div className="shrink-0 border-b border-line px-4 py-3">
            <div className="flex flex-wrap items-center gap-2">
              <h3 className="text-base font-semibold text-white">{selected.name}</h3>
              <span className="font-mono text-xs text-slate-500">{selected.id}</span>
              <span className="ml-auto text-xs text-slate-400">{selected.status}</span>
            </div>
            {selected.task && <p className="mt-1 line-clamp-3 text-sm text-slate-400">{selected.task}</p>}
            {selected.error && <p className="mt-1 text-xs text-red-300">{selected.error}</p>}
          </div>
          <div ref={scroller} className="min-h-0 flex-1 space-y-2 overflow-y-auto p-4">
            {truncated && <p className="text-xs text-slate-500">Showing the latest 400 events.</p>}
            {!events.length && <p className="text-sm text-slate-500">No activity yet.</p>}
            {events.map((e) => (
              <EventRow key={`${e.seq}-${e.status ?? ""}`} event={e} />
            ))}
          </div>
          <SteerBox
            runId={runId}
            agent={selected}
            active={active}
            steering={(flow.steering ?? []).filter((s) => !s.agent_id || s.agent_id === selected.id)}
            onSteered={onSteered}
          />
        </div>
      )}
    </div>
  );
}

export function EventRow({ event, who }: { event: AgentEvent; who?: string }) {
  const [open, setOpen] = useState(false);
  if (event.kind === "tool") {
    return (
      <div className="rounded-lg border border-line bg-black/30 text-xs">
        <button onClick={() => setOpen(!open)} className="flex w-full items-center gap-2 px-3 py-2 text-left">
          <Wrench className="h-3.5 w-3.5 text-slate-500" />
          {who && <span className="text-slate-400">{who}</span>}
          <span className="font-mono text-bolt-bright">{event.tool}</span>
          <span className={cx("ml-1", event.status === "running" ? "text-bolt animate-pulse" : event.status === "failed" || event.status === "error" ? "text-red-300" : "text-slate-500")}>
            {event.status}
          </span>
          <span className="ml-auto text-slate-600">{time(event.at)}</span>
        </button>
        {open && (
          <div className="space-y-2 border-t border-line px-3 py-2">
            <pre className="max-h-60 overflow-auto whitespace-pre-wrap break-all font-mono text-[11px] text-slate-300">{event.args}</pre>
            {event.result && (
              <pre className="max-h-72 overflow-auto whitespace-pre-wrap break-all font-mono text-[11px] text-slate-400">{event.result}</pre>
            )}
          </div>
        )}
      </div>
    );
  }
  const operator = event.kind === "operator";
  return (
    <div className={cx("flex gap-2 rounded-lg px-3 py-2 text-sm", operator ? "border border-pink-400/30 bg-pink-400/5" : "bg-white/[0.02]")}>
      {operator ? <User className="mt-0.5 h-4 w-4 shrink-0 text-pink-300" /> : <Bot className="mt-0.5 h-4 w-4 shrink-0 text-bolt" />}
      <div className="min-w-0 flex-1">
        <p className="mb-0.5 text-[11px] text-slate-500">
          {operator ? "Operator" : (who ?? "Agent")} · {time(event.at)}
        </p>
        <p className="whitespace-pre-wrap break-words text-slate-200">{event.text}</p>
      </div>
    </div>
  );
}

function SteerBox({
  runId,
  agent,
  active,
  steering,
  onSteered,
}: {
  runId: string | null;
  agent: LiveAgent;
  active: boolean;
  steering: Steering[];
  onSteered: () => void;
}) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const canSteer = active && runId && LIVE.has(agent.status);

  const send = async () => {
    if (!runId || !text.trim()) return;
    setBusy(true);
    setError(null);
    setNote(null);
    try {
      const r = await api.steer(runId, text.trim(), agent.id);
      if (r.status === "rejected") setError(r.error ?? "The agent could not take the instruction.");
      else {
        setText("");
        setNote(r.status === "delivered" ? "Delivered. The agent reads it after its current step." : "Queued. The engine picks it up within a few seconds.");
      }
      onSteered();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-2 border-t border-line p-3">
      {steering.length > 0 && (
        <ul className="space-y-1 text-xs">
          {steering.slice(-3).map((s) => (
            <li key={s.id} className="flex min-w-0 gap-2 text-slate-400">
              <span className={cx(s.status === "delivered" ? "text-emerald-300" : s.status === "rejected" ? "text-red-300" : "text-amber-300")}>
                {s.status}
              </span>
              <span className="truncate">{s.message}</span>
            </li>
          ))}
        </ul>
      )}
      <div className="flex items-end gap-2">
        <textarea
          rows={2}
          value={text}
          disabled={!canSteer || busy}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) void send();
          }}
          placeholder={canSteer ? `Tell ${agent.name} what to do next (Ctrl+Enter to send)` : "Steering works while this agent is running."}
          className={cx(inputClass, "resize-none")}
        />
        <Button onClick={send} disabled={!canSteer || busy || !text.trim()}>
          <Send className="h-4 w-4" /> Steer
        </Button>
      </div>
      {note && <p className="text-xs text-emerald-300">{note}</p>}
      <ErrorBox message={error} />
    </div>
  );
}
