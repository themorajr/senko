import { useCallback, useEffect, useRef, useState } from "react";
import { Bot, KeyRound, Send, Timer, User, Zap } from "lucide-react";
import { api, ApiError, type Chat, type ChatEntry, type InputRequest, type LiveAgent } from "./api";
import { TERMS, roleStyle } from "./roles";
import { Button, Card, cx, inputClass } from "./ui";

const LIVE = new Set(["running", "waiting"]);
const QUICK = ["What are you working on right now?", "Summarize what you found so far.", "Stop testing that and move on."];

function clock(at: string | null | undefined): string {
  return at ? new Date(at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "";
}

/** Seconds left on a request. Counts locally from the server's figure, so clock skew does not matter. */
export function useCountdown(request: InputRequest | null): number {
  const [deadline, setDeadline] = useState<number | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const id = request?.id;
  const serverLeft = request?.seconds_left;
  const expires = request?.expires_at;
  useEffect(() => {
    if (!id) return setDeadline(null);
    const left = serverLeft ?? Math.max(0, (new Date(expires ?? 0).getTime() - Date.now()) / 1000);
    const next = Date.now() + left * 1000;
    setDeadline((d) => (d === null || Math.abs(d - next) > 2000 ? next : d));
  }, [id, serverLeft, expires]);
  useEffect(() => {
    if (!id) return;
    const timer = setInterval(() => setNow(Date.now()), 250);
    return () => clearInterval(timer);
  }, [id]);
  if (deadline === null) return Math.ceil(serverLeft ?? 1);
  return Math.max(0, Math.ceil((deadline - now) / 1000));
}

const validAmount = (v: string) => /^\d{1,5}(\.\d{1,2})?$/.test(v.trim()) && Number(v) > 0;
const amountAnswer = (v: string) => `Continue: add $${Number(v).toFixed(2)}`;

export function AnswerForm({
  runId,
  request,
  onDone,
  compact,
  draft,
  onDraft,
}: {
  runId: string;
  request: InputRequest;
  onDone: (status: string) => void;
  compact?: boolean;
  /** Text typed before the form was hidden, and where to keep it. */
  draft?: string;
  onDraft?: (text: string) => void;
}) {
  const [value, setText] = useState(draft ?? "");
  const setValue = (text: string) => {
    setText(text);
    onDraft?.(text);
  };
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const left = useCountdown(request);
  const total = request.timeout_seconds || 120;

  const submit = async (picked?: string) => {
    const answer = (picked ?? value).trim();
    if (!answer) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api.answerRequest(runId, request.id, answer);
      if (r.status === "rejected") setError(r.error ?? "The agent is no longer waiting.");
      else onDone(r.status);
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-2">
      {request.kind === "decision" ? (
        <div className="flex flex-col gap-2">
          {(request.options ?? []).map((option) => (
            <Button
              key={option}
              kind={option === request.default_option ? "ghost" : "primary"}
              onClick={() => void submit(option)}
              disabled={busy || left === 0}
            >
              {option}
            </Button>
          ))}
          {request.custom_amount && (
            <div className="flex items-center gap-2">
              <span className="whitespace-nowrap text-sm text-slate-400">Add $</span>
              <input
                className={inputClass + " w-28 font-mono"}
                value={value}
                onChange={(e) => setValue(e.target.value.replace(/[^0-9.]/g, ""))}
                onKeyDown={(e) => e.key === "Enter" && validAmount(value) && void submit(amountAnswer(value))}
                inputMode="decimal"
                placeholder="5.00"
                disabled={busy || left === 0}
                aria-label="Amount to add in USD"
              />
              <Button onClick={() => void submit(amountAnswer(value))} disabled={busy || !validAmount(value) || left === 0}>
                <span className="whitespace-nowrap">Add and continue</span>
              </Button>
            </div>
          )}
        </div>
      ) : (
      <div className="flex items-center gap-2">
        <input
          autoFocus={!compact}
          className={inputClass + " font-mono text-lg tracking-[0.3em]"}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && void submit()}
          inputMode={request.kind === "otp" ? "numeric" : "text"}
          autoComplete={request.kind === "otp" ? "one-time-code" : "off"}
          placeholder={request.kind === "otp" ? "123456" : "Answer"}
          disabled={busy || left === 0}
          aria-label="Answer for the agent"
        />
        <Button onClick={() => void submit()} disabled={busy || !value.trim() || left === 0}>
          <Send className="h-4 w-4" /> Send
        </Button>
      </div>
      )}
      <div className="h-1.5 overflow-hidden rounded-full bg-white/5">
        <div
          className={cx("h-full transition-[width] duration-300", left <= 15 ? "bg-red-400" : left <= 40 ? "bg-amber-300" : "bg-bolt")}
          style={{ width: `${Math.min(100, (left / total) * 100)}%` }}
        />
      </div>
      <p className="flex items-center gap-1 text-xs text-slate-400">
        <Timer className="h-3.5 w-3.5" />
        {request.kind === "decision"
          ? left > 0
            ? `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} left. With no answer, ${request.agent_name ?? roleStyle("main").label} goes with: ${request.default_option}`
            : `Time is up. ${request.agent_name ?? roleStyle("main").label} went with: ${request.default_option}`
          : left > 0
            ? `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")} left. Only this agent is paused; the others keep working.`
            : "Time is up. The agent carries on without logging in."}
      </p>
      {error && <p className="text-xs text-red-300">{error}</p>}
    </div>
  );
}

function RequestBubble({ runId, entry, active, onChange }: { runId: string; entry: ChatEntry; active: boolean; onChange: () => void }) {
  const req = entry.request!;
  const tone =
    req.status === "pending" ? "border-amber-400/50 bg-amber-400/5" : req.status === "answered" ? "border-emerald-400/30" : "border-line";
  return (
    <div className={cx("max-w-[85%] space-y-2 rounded-xl border px-4 py-3", tone)}>
      <p className="flex items-center gap-2 senko-eyebrow text-amber-200">
        <KeyRound className="h-3.5 w-3.5" /> {entry.agent_name ?? "Agent"} needs your input
        <span className="font-normal normal-case text-slate-500">{clock(entry.created_at)}</span>
      </p>
      <p className="whitespace-pre-wrap text-sm text-slate-100">{entry.message}</p>
      {req.status === "pending" && active ? (
        <AnswerForm runId={runId} request={req} onDone={onChange} compact />
      ) : (
        <p className={cx("text-xs", req.status === "answered" ? "text-emerald-300" : "text-slate-500")}>
          {req.status === "answered" ? "Answered (the answer is not stored or shown)." : req.status === "pending" ? "Waiting." : `No answer (${req.status}). The agent carried on.`}
        </p>
      )}
    </div>
  );
}

function Bubble({ entry, names }: { entry: ChatEntry; names: Map<string, string> }) {
  const mine = entry.role === "operator";
  const who = mine ? "You" : entry.agent_name ?? names.get(entry.agent_id ?? "") ?? "Agent";
  const to = mine && entry.agent_id ? names.get(entry.agent_id) : null;
  return (
    <div className={cx("flex gap-2", mine && "flex-row-reverse")}>
      <span className={cx("mt-1 grid h-7 w-7 shrink-0 place-items-center rounded-full", mine ? "bg-bolt/20 text-bolt-bright" : "bg-white/5 text-slate-300")}>
        {mine ? <User className="h-4 w-4" /> : <Bot className="h-4 w-4" />}
      </span>
      <div className={cx("max-w-[80%] space-y-1 rounded-2xl px-4 py-2.5", mine ? "bg-bolt/15 text-slate-50" : "border border-line bg-panel text-slate-100")}>
        <p className="text-[11px] text-slate-400">
          {who}
          {to && ` → ${to}`}
          {entry.kind === "steer" && " · instruction"} · {clock(entry.created_at)}
        </p>
        <p className="whitespace-pre-wrap text-sm leading-relaxed">{entry.message}</p>
        {mine && entry.status && entry.status !== "delivered" && (
          <p className={cx("text-[11px]", entry.status === "rejected" ? "text-red-300" : "text-amber-300")}>
            {entry.status === "rejected" ? `Not delivered: ${entry.error ?? "the agent has finished"}` : "Queued…"}
          </p>
        )}
      </div>
    </div>
  );
}

export default function ThunderlinePanel({ runId, agents, active, board }: { runId: string; agents: LiveAgent[]; active: boolean; board?: boolean }) {
  const [chat, setChat] = useState<Chat | null>(null);
  const [text, setText] = useState("");
  const [agentId, setAgentId] = useState<string>(""); // "" = root agent
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const scroller = useRef<HTMLDivElement | null>(null);
  const count = chat?.messages.length ?? 0;

  const load = useCallback(() => {
    api.chat(runId).then(setChat).catch(() => undefined);
  }, [runId]);

  useEffect(() => {
    load();
    if (!active) return;
    const timer = setInterval(load, 1500);
    return () => clearInterval(timer);
  }, [load, active]);

  useEffect(() => {
    // Scroll only the message list (scrollIntoView would also move the page).
    const box = scroller.current;
    if (box) box.scrollTop = box.scrollHeight;
  }, [count]);

  const names = new Map(agents.map((a) => [a.id, a.name]));
  const root = agents.find((a) => !a.parent_id);
  const waitingReply = (() => {
    const msgs = chat?.messages ?? [];
    const last = [...msgs].reverse().find((m) => m.role === "operator" && m.kind === "chat");
    return !!last && last.status === "delivered" && !msgs.some((m) => m.kind === "reply" && m.reply_to === last.id);
  })();

  const send = async (message: string) => {
    if (!message.trim()) return;
    setBusy(true);
    setError(null);
    try {
      const r = await api.sendChat(runId, message.trim(), agentId || null);
      if (r.status === "rejected") setError(r.error ?? "The agent could not take the message.");
      else setText("");
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card className="flex min-h-[320px] flex-1 flex-col !p-0 max-lg:h-[80dvh] max-lg:flex-none">
      <div className="flex shrink-0 flex-wrap items-center gap-2 border-b border-line px-4 py-2.5">
        <Zap className="h-4 w-4 text-bolt" />
        <span className="font-semibold text-white">Thunderline</span>
        <span className="text-xs text-slate-500">
          {board
            ? `Talk to ${roleStyle("main").label}: your message stays on the ${TERMS.grid} as an order for ${roleStyle("planner").label} and every ${roleStyle("worker").label}.`
            : "Talk to the agents while they work. They answer after their current step."}
        </span>
        <select
          className="ml-auto max-w-[240px] rounded-lg border border-line bg-black/40 px-2 py-1 text-xs text-slate-200 focus:border-bolt focus:outline-none"
          value={agentId}
          onChange={(e) => setAgentId(e.target.value)}
          aria-label="Talk to"
        >
          <option value="">
            {board ? `${roleStyle("main").label} (the whole mission)` : root ? `${root.name} (main agent)` : "Main agent"}
          </option>
          {agents
            .filter((a) => (board || a.parent_id) && LIVE.has(a.status))
            .map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
              </option>
            ))}
        </select>
      </div>
      <div ref={scroller} className="min-h-0 flex-1 space-y-3 overflow-y-auto px-4 py-4">
        {!count && (
          <p className="mx-auto mt-16 max-w-md text-center text-sm text-slate-500">
            {active
              ? "Ask the main agent what it is doing, add work (\"also test the password reset\") or remove it (\"skip /billing\"). Replies show up here."
              : "No conversation in this run."}
          </p>
        )}
        {chat?.messages.map((m) =>
          m.kind === "request" ? (
            <RequestBubble key={m.id} runId={runId} entry={m} active={active} onChange={load} />
          ) : (
            <Bubble key={m.id} entry={m} names={names} />
          )
        )}
        {waitingReply && active && (
          <p className="flex items-center gap-2 pl-9 text-xs text-slate-500">
            <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-bolt" /> The agent reads your message after its current step…
          </p>
        )}
      </div>
      <div className="shrink-0 space-y-2 border-t border-line p-3">
        {active && (
          <div className="flex gap-1.5 max-md:overflow-x-auto max-md:pb-1 md:flex-wrap">
            {QUICK.map((q) => (
              <button
                key={q}
                disabled={busy}
                onClick={() => void send(q)}
                className="shrink-0 rounded-full border border-line px-2.5 py-1 text-xs text-slate-300 hover:border-bolt hover:text-bolt-bright disabled:opacity-40"
              >
                {q}
              </button>
            ))}
          </div>
        )}
        <div className="flex items-end gap-2">
          <textarea
            rows={2}
            className={inputClass + " resize-none"}
            value={text}
            disabled={!active || busy}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                void send(text);
              }
            }}
            placeholder={active ? "Message the agent… (Enter to send, Shift+Enter for a new line)" : "The run has ended."}
          />
          <Button onClick={() => void send(text)} disabled={!active || busy || !text.trim()}>
            <Send className="h-4 w-4" /> Send
          </Button>
        </div>
        {error && <p className="text-xs text-red-300">{error}</p>}
      </div>
    </Card>
  );
}
