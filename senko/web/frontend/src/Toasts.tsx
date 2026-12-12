import { useEffect, useRef, useState } from "react";
import { Bug, CheckCircle2, OctagonX, X } from "lucide-react";
import { api } from "./api";
import { cx } from "./ui";

type Toast = { id: string; kind: "critical" | "done" | "failed"; title: string; body: string; targetId: string; tab: "findings" | "runs"; ttl: number };

const ENDED = new Set(["completed", "failed", "stopped"]);
const POLL_MS = 8000;

/** In-app alerts (top right): a new Critical finding, a run that finished or failed.
 *  The first poll only learns what already exists, so opening Senko does not replay history. */
export default function Toasts({ onOpenTarget }: { onOpenTarget: (id: string, tab: "findings" | "runs") => void }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const seen = useRef<{ status: Map<string, string>; crit: Set<string> } | null>(null);
  const names = useRef(new Map<string, string>());

  useEffect(() => {
    let alive = true;
    const nameOf = async (targetId: string) => {
      if (!names.current.has(targetId)) {
        const t = await api.target(targetId).catch(() => null);
        names.current.set(targetId, t ? `${t.name}${t.tenant_name ? ` · ${t.tenant_name}` : ""}` : "a target");
      }
      return names.current.get(targetId)!;
    };
    const poll = async () => {
      const runs = await api.allRuns().catch(() => null);
      if (!runs || !alive) return;
      const status = new Map(runs.map((r) => [r.id, r.status]));
      const crit = new Set(
        runs.flatMap((r) => (r.findings ?? []).filter((f) => f.severity === "critical").map((f) => `${r.id}:${f.id}`))
      );
      const before = seen.current;
      seen.current = { status, crit };
      if (!before) return;
      const fresh: Toast[] = [];
      for (const r of runs) {
        for (const f of r.findings ?? []) {
          const key = `${r.id}:${f.id}`;
          if (f.severity === "critical" && !before.crit.has(key)) {
            fresh.push({ id: key, kind: "critical", title: "New Critical finding", body: f.title, targetId: r.target_id, tab: "findings", ttl: 20000 });
          }
        }
        const was = before.status.get(r.id);
        if (was && was !== r.status && ENDED.has(r.status) && !ENDED.has(was)) {
          const failed = r.status === "failed";
          fresh.push({
            id: `${r.id}:${r.status}`,
            kind: failed ? "failed" : "done",
            title: failed ? "Run failed" : r.status === "stopped" ? "Run stopped" : "Run finished",
            body: `${r.run_name ?? r.id}, ${r.finding_count ?? (r.findings ?? []).length} findings`,
            targetId: r.target_id,
            tab: failed ? "runs" : "findings",
            ttl: failed ? 15000 : 10000,
          });
        }
      }
      for (const t of fresh) t.body = `${await nameOf(t.targetId)}: ${t.body}`;
      if (alive && fresh.length) setToasts((cur) => [...fresh, ...cur].slice(0, 5));
    };
    void poll();
    const timer = setInterval(() => void poll(), POLL_MS);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, []);

  // Each toast leaves on its own after a while; hovering does not matter, a click opens it.
  useEffect(() => {
    if (!toasts.length) return;
    const next = Math.min(...toasts.map((t) => t.ttl));
    const timer = setTimeout(() => setToasts((cur) => cur.map((t) => ({ ...t, ttl: t.ttl - next })).filter((t) => t.ttl > 0)), next);
    return () => clearTimeout(timer);
  }, [toasts]);

  const close = (id: string) => setToasts((cur) => cur.filter((t) => t.id !== id));
  const STYLE = {
    critical: { icon: Bug, ring: "border-[#ff4d6d]/60 shadow-[0_10px_40px_-10px_rgba(255,77,109,0.55)]", text: "text-[#ff8099]" },
    done: { icon: CheckCircle2, ring: "border-emerald-400/40 shadow-[0_10px_40px_-14px_rgba(52,211,153,0.45)]", text: "text-emerald-300" },
    failed: { icon: OctagonX, ring: "border-red-400/50 shadow-[0_10px_40px_-14px_rgba(248,113,113,0.5)]", text: "text-red-300" },
  } as const;

  return (
    <div className="pointer-events-none fixed right-4 top-4 z-50 flex w-[360px] max-w-[calc(100vw-2rem)] flex-col gap-2" role="status" aria-live="polite">
      {toasts.map((t) => {
        const st = STYLE[t.kind];
        return (
          <div key={t.id} className={cx("senko-toast pointer-events-auto flex items-start gap-3 rounded-xl border bg-[#0a0e15]/95 p-3.5 backdrop-blur", st.ring)}>
            <st.icon className={cx("mt-0.5 h-5 w-5 shrink-0", st.text)} aria-hidden />
            <button
              onClick={() => {
                close(t.id);
                onOpenTarget(t.targetId, t.tab);
              }}
              className="min-w-0 flex-1 text-left active:scale-100"
            >
              <span className={cx("block font-display text-sm font-semibold", st.text)}>{t.title}</span>
              <span className="mt-0.5 line-clamp-2 block text-[13px] text-slate-300">{t.body}</span>
              <span className="mt-1 block text-[11px] text-slate-500">Click to open</span>
            </button>
            <button onClick={() => close(t.id)} aria-label="Dismiss" className="grid h-7 w-7 shrink-0 place-items-center rounded-md text-slate-500 hover:bg-white/5 hover:text-white">
              <X className="h-4 w-4" />
            </button>
          </div>
        );
      })}
    </div>
  );
}
