import { useEffect, useRef, useState } from "react";
import { BellRing, KeyRound, X } from "lucide-react";
import { api, type InputRequest } from "./api";
import { AnswerForm, useCountdown } from "./Thunderline";
import { roleStyle } from "./roles";
import { Overlay, cx } from "./ui";

function beep() {
  try {
    const ctx = new AudioContext();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.frequency.value = 880;
    gain.gain.setValueAtTime(0.08, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.0001, ctx.currentTime + 0.35);
    osc.connect(gain).connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.35);
  } catch {
    // Audio may be blocked until the user interacts with the page.
  }
}

function Toast({ request, onOpen }: { request: InputRequest; onOpen: () => void }) {
  const left = useCountdown(request);
  return (
    <button
      onClick={onOpen}
      className="pointer-events-auto flex w-full items-center gap-3 rounded-xl border border-amber-400/50 bg-[#0b0f14] px-4 py-3 text-left shadow-[0_0_24px_rgba(245,197,66,0.25)] hover:border-amber-300"
    >
      <BellRing className="h-5 w-5 shrink-0 animate-pulse text-amber-300" />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-sm font-semibold text-white">
          {request.kind === "otp" ? "OTP needed" : request.kind === "decision" ? request.decision_kind === "budget" ? "Budget 90% used" : `${request.agent_name ?? roleStyle("main").label} asks` : "Input needed"} · {request.target_name}
        </span>
        <span className="block truncate text-xs text-slate-400">{request.question}</span>
      </span>
      <span className={cx("font-mono text-sm", left <= 15 ? "text-red-300" : "text-amber-200")}>
        {Math.floor(left / 60)}:{String(left % 60).padStart(2, "0")}
      </span>
    </button>
  );
}

/**
 * App-wide watcher for agents waiting on the operator (OTP, CAPTCHA...).
 * The first request opens a popup with a countdown. The others, and one the operator hid,
 * wait as a toast: a new request never replaces the popup somebody is typing in.
 */
export default function OperatorRequests({ onOpenTarget }: { onOpenTarget: (targetId: string) => void }) {
  const [requests, setRequests] = useState<InputRequest[]>([]);
  const [openId, setOpenId] = useState<string | null>(null);
  const drafts = useRef(new Map<string, string>()); // answers typed but not sent yet
  const [answered, setAnswered] = useState<string | null>(null);
  const seen = useRef<Set<string>>(new Set());

  useEffect(() => {
    let stop = false;
    const poll = () =>
      api
        .openRequests()
        .then((items) => {
          if (stop) return;
          setRequests(items);
          const fresh = items.filter((r) => !seen.current.has(r.id));
          fresh.forEach((r) => seen.current.add(r.id));
          if (fresh.length) {
            beep();
            setOpenId((cur) => (items.some((r) => r.id === cur) ? cur : fresh[0].id));
          }
        })
        .catch(() => undefined);
    poll();
    const timer = setInterval(poll, 1500);
    return () => {
      stop = true;
      clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    const base = document.title.replace(/^\(\d+\) /, "");
    document.title = requests.length ? `(${requests.length}) ${base}` : base;
  }, [requests.length]);

  const open = requests.find((r) => r.id === openId) ?? null;
  const toasts = requests.filter((r) => r.id !== openId);

  return (
    <>
      {answered && (
        <div className="rounded-xl border border-emerald-400/40 bg-[#0b0f14] px-4 py-3 text-sm text-emerald-200">
          Sent. The run continues with your answer.
        </div>
      )}
      {toasts.length > 0 && !answered && (
        <div className="w-full space-y-2">
          {toasts.map((r) => (
            <Toast key={r.id} request={r} onOpen={() => setOpenId(r.id)} />
          ))}
        </div>
      )}
      {open && open.run_id && (
        <Overlay className="z-[65] grid place-items-center bg-black/70 p-4 backdrop-blur-sm" closeOnBackdrop={false} onClose={() => setOpenId(null)}>
          <div role="dialog" aria-modal="true" className="w-full max-w-lg space-y-4 rounded-2xl border border-amber-400/50 bg-[#0b0f14] p-6 shadow-[0_0_40px_rgba(245,197,66,0.2)]">
            <div className="flex items-start gap-3">
              <span className="grid h-10 w-10 shrink-0 place-items-center rounded-full bg-amber-400/15 text-amber-300">
                <KeyRound className="h-5 w-5" />
              </span>
              <div className="min-w-0 flex-1">
                <p className="senko-eyebrow text-amber-200">
                  {open.kind === "otp" ? "One-time code needed" : open.kind === "captcha" ? "CAPTCHA needed" : open.kind === "decision" ? "Decision needed" : "Input needed"}
                </p>
                <h2 className="text-lg font-semibold text-white">
                  {open.target_name}
                  {open.tenant_name && <span className="font-normal text-slate-400"> · {open.tenant_name}</span>}
                </h2>
                <p className="text-xs text-slate-500">asked by {open.agent_name ?? "an agent"}</p>
              </div>
              <button
                className="text-slate-500 hover:text-white"
                onClick={() => setOpenId(null)}
                aria-label="Hide"
                title="Hide (the agent keeps waiting; a card at the bottom right opens this again)"
              >
                <X className="h-5 w-5" />
              </button>
            </div>
            <p className="whitespace-pre-wrap rounded-lg border border-line bg-black/40 px-4 py-3 text-sm text-slate-100">{open.question}</p>
            <AnswerForm
              key={open.id}
              runId={open.run_id}
              request={open}
              draft={drafts.current.get(open.id)}
              onDraft={(text) => drafts.current.set(open.id, text)}
              onDone={() => {
                setRequests((rs) => rs.filter((r) => r.id !== open.id));
                setOpenId(null);
                setAnswered(open.id);
                setTimeout(() => setAnswered(null), 3000);
              }}
            />
            {open.target_id && (
              <button
                className="text-xs text-bolt hover:underline"
                onClick={() => {
                  setOpenId(null);
                  onOpenTarget(open.target_id!);
                }}
              >
                Open the target's Thunderline
              </button>
            )}
          </div>
        </Overlay>
      )}
    </>
  );
}
