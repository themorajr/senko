import { useState } from "react";
import { ArrowDown, ArrowUp, Layers, Plus, X } from "lucide-react";
import { api, ApiError, type QueueTask, type StrikerQueue } from "./api";
import { TERMS, roleStyle } from "./roles";
import { Button, ErrorBox, StatusPill, cx, inputClass } from "./ui";

// The Striker pool's queue (v0.9.0d): Cortex queues tasks on the Grid and Senko
// starts a Striker for each one as soon as a slot is free. The operator can add a
// task, move a waiting task up or down, or cancel one.

const ORDER: Record<string, number> = { in_progress: 0, pending: 1, blocked: 2, partial: 3, done: 4, cancelled: 5 };

function minutesSince(iso: string | null): string {
  if (!iso) return "";
  const m = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 60000));
  return `${m} min`;
}

export default function QueuePanel({
  runId,
  queue,
  active,
  onChange,
}: {
  runId: string;
  queue: StrikerQueue;
  active: boolean;
  onChange: () => void;
}) {
  const [error, setError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [showDone, setShowDone] = useState(false);
  const c = queue.counts;
  const striker = roleStyle("worker");

  const act = (fn: () => Promise<unknown>) => {
    setError(null);
    fn()
      .then(onChange)
      .catch((e) => setError(e instanceof ApiError ? e.message : String(e)));
  };

  const rows = [...queue.tasks].sort(
    (a, b) => (ORDER[a.status] ?? 9) - (ORDER[b.status] ?? 9) || b.priority - a.priority || a.created_at.localeCompare(b.created_at)
  );
  const finished = rows.filter((t) => !["in_progress", "pending"].includes(t.status));
  const shown = showDone ? rows : rows.filter((t) => ["in_progress", "pending"].includes(t.status));

  return (
    <section className="space-y-2">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <h3 className="flex items-center gap-2 text-sm font-semibold uppercase tracking-wide text-slate-400">
          <Layers className="h-4 w-4 text-bolt" /> {TERMS.strikers} queue
        </h3>
        <SlotBar used={queue.running} slots={queue.slots} />
        <span className="text-xs text-slate-400">
          {c.ready ?? 0} ready · {(c.pending ?? 0) - (c.ready ?? 0)} waiting · {c.done ?? 0} done · {c.partial ?? 0} partial ·{" "}
          {c.blocked ?? 0} blocked
        </span>
        <div className="ml-auto flex gap-2">
          {finished.length > 0 && (
            <Button kind="ghost" onClick={() => setShowDone((v) => !v)}>
              {showDone ? "Hide finished" : `Show finished (${finished.length})`}
            </Button>
          )}
          {active && (
            <Button kind="ghost" onClick={() => setAdding((v) => !v)}>
              <Plus className="h-3.5 w-3.5" /> Add task
            </Button>
          )}
        </div>
      </div>
      <ErrorBox message={error} />
      {adding && (
        <AddQueueTask
          runId={runId}
          onDone={() => {
            setAdding(false);
            onChange();
          }}
        />
      )}
      <div className="overflow-hidden rounded-xl border border-line">
        {shown.length === 0 && (
          <p className="bg-panel px-4 py-3 text-sm text-slate-500">
            {queue.tasks.length === 0
              ? `${roleStyle("planner").label} has not queued any task yet.`
              : "Nothing running or waiting."}
          </p>
        )}
        {shown.map((t) => (
          <QueueRow
            key={t.id}
            task={t}
            label={striker.label}
            active={active}
            onUp={() => act(() => api.queuePriority(runId, t.id, Math.min(100, t.priority + 10)))}
            onDown={() => act(() => api.queuePriority(runId, t.id, Math.max(0, t.priority - 10)))}
            onCancel={() => act(() => api.cancelQueueTask(runId, t.id))}
          />
        ))}
      </div>
    </section>
  );
}

function SlotBar({ used, slots }: { used: number; slots: number }) {
  return (
    <span className="inline-flex items-center gap-2 text-xs text-slate-300" title={`${used} of ${slots} slots in use`}>
      <span className="flex gap-0.5">
        {Array.from({ length: Math.max(slots, used) }, (_, i) => (
          <span key={i} className={cx("h-3 w-2 rounded-sm", i < used ? "bg-bolt shadow-[0_0_6px_#1fb6ff]" : "bg-white/10")} />
        ))}
      </span>
      <b className="font-mono text-white">
        {used}/{slots}
      </b>
    </span>
  );
}

function QueueRow({
  task: t,
  label,
  active,
  onUp,
  onDown,
  onCancel,
}: {
  task: QueueTask;
  label: string;
  active: boolean;
  onUp: () => void;
  onDown: () => void;
  onCancel: () => void;
}) {
  const running = t.status === "in_progress";
  const status = t.status === "pending" && t.ready ? "ready" : t.status === "pending" ? "waiting" : t.status;
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 border-b border-line bg-panel px-4 py-2 last:border-b-0">
      <StatusPill status={status === "ready" ? "queued" : status === "waiting" ? "pending" : status} />
      {status === "ready" && <span className="text-[10px] uppercase tracking-wide text-bolt">ready</span>}
      <span className="w-16 shrink-0 text-xs uppercase text-slate-500">{t.role}</span>
      <span className="min-w-0 flex-1 truncate text-sm text-slate-100" title={t.relay?.summary ?? t.note ?? ""}>
        {t.title}
        {t.mutating && <span className="ml-2 rounded border border-amber-400/40 px-1 text-[10px] uppercase text-amber-300">changes data</span>}
        {t.created_by === "operator" && <span className="ml-2 text-[10px] uppercase text-violet-300">operator</span>}
      </span>
      {t.host && <span className="hidden font-mono text-xs text-slate-500 lg:inline">{t.host}</span>}
      <span className="shrink-0 font-mono text-xs text-slate-400">
        {running
          ? `${label} · ${t.turns_used}/${t.turn_budget} turns · ${minutesSince(t.claimed_at)}`
          : t.status === "pending"
            ? `prio ${t.priority}${t.attempts ? ` · try ${t.attempts + 1}` : ""}`
            : `${t.turns_used}/${t.turn_budget} turns`}
      </span>
      {active && t.status === "pending" && (
        <span className="flex shrink-0 gap-1">
          <IconButton title="Move up" onClick={onUp}>
            <ArrowUp className="h-3.5 w-3.5" />
          </IconButton>
          <IconButton title="Move down" onClick={onDown}>
            <ArrowDown className="h-3.5 w-3.5" />
          </IconButton>
        </span>
      )}
      {active && (running || t.status === "pending") && (
        <IconButton title={running ? `Cancel (stops the ${label})` : "Cancel"} onClick={onCancel}>
          <X className="h-3.5 w-3.5" />
        </IconButton>
      )}
      {t.relay && <p className="w-full truncate pl-1 text-xs text-slate-500">{TERMS.relay}: {t.relay.summary}</p>}
    </div>
  );
}

function IconButton({ title, onClick, children }: { title: string; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      title={title}
      aria-label={title}
      onClick={onClick}
      className="rounded-md border border-line p-1 text-slate-400 hover:border-bolt/50 hover:text-white"
    >
      {children}
    </button>
  );
}

function AddQueueTask({ runId, onDone }: { runId: string; onDone: () => void }) {
  const [title, setTitle] = useState("");
  const [objective, setObjective] = useState("");
  const [role, setRole] = useState("general");
  const [mutating, setMutating] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = () => {
    setBusy(true);
    setError(null);
    api
      .queueTask(runId, { title: title.trim(), objective: objective.trim(), role, mutating, priority: 90 })
      .then(onDone)
      .catch((e) => setError(e instanceof ApiError ? e.message : String(e)))
      .finally(() => setBusy(false));
  };
  return (
    <div className="space-y-2 rounded-xl border border-bolt/30 bg-panel p-4">
      <input className={inputClass} placeholder="Title, e.g. Check /admin for default credentials" value={title} onChange={(e) => setTitle(e.target.value)} />
      <textarea
        className={inputClass + " min-h-20"}
        placeholder="Objective: what to test, where, what success looks like"
        value={objective}
        onChange={(e) => setObjective(e.target.value)}
      />
      <div className="flex flex-wrap items-center gap-3">
        <select className={inputClass + " w-40"} value={role} onChange={(e) => setRole(e.target.value)}>
          {["recon", "mapping", "vuln", "exploit", "general"].map((r) => (
            <option key={r}>{r}</option>
          ))}
        </select>
        <label className="flex items-center gap-2 text-sm text-slate-300">
          <input type="checkbox" checked={mutating} onChange={(e) => setMutating(e.target.checked)} /> Changes data on the target
        </label>
        <span className="text-xs text-slate-500">Starts before {roleStyle("planner").label}'s tasks (priority 90).</span>
        <span className="ml-auto">
          <Button disabled={busy || !title.trim() || !objective.trim()} onClick={submit}>
            Queue it
          </Button>
        </span>
      </div>
      <ErrorBox message={error} />
    </div>
  );
}
