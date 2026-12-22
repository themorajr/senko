import { useEffect, useState } from "react";
import { ArrowLeft, Building2, LayoutDashboard, Plus, Search } from "lucide-react";
import { api, SEVERITIES, type Target, type Tenant } from "./api";
import { SEV_COLOR, SEV_LABEL } from "./charts";
import { cx, plural } from "./ui";

/** Where a target stands right now, for the dot next to its name. */
function targetState(t: Target): { label: string; dot: string; live?: boolean } {
  if (t.paused) return { label: "Paused", dot: "bg-violet-400" };
  if (t.active) return { label: "Running", dot: "", live: true };
  const s = t.last_run?.status;
  if (!s) return { label: "Never scanned", dot: "bg-slate-600" };
  if (s === "completed") return { label: "Last run completed", dot: "bg-emerald-400" };
  if (s === "failed") return { label: "Last run failed", dot: "bg-red-400" };
  return { label: `Last run ${s}`, dot: "bg-slate-400" };
}

/** Severity dots: one coloured dot per level that has open findings, with its count. */
function VulnDots({ target, compact }: { target: Target; compact?: boolean }) {
  const levels = SEVERITIES.filter((s) => target.severity[s] > 0);
  if (!levels.length) return compact ? null : <span className="text-[11px] text-slate-600">no findings</span>;
  return (
    <span
      className="inline-flex items-center gap-1.5"
      title={levels.map((s) => `${SEV_LABEL[s]} ${target.severity[s]}`).join(", ")}
      aria-label={levels.map((s) => `${target.severity[s]} ${SEV_LABEL[s]}`).join(", ")}
    >
      {levels.map((s) => (
        <span key={s} className="inline-flex items-center gap-0.5 font-mono text-[10px] text-slate-400">
          <span className="h-1.5 w-1.5 rounded-full" style={{ background: SEV_COLOR[s], boxShadow: `0 0 6px ${SEV_COLOR[s]}99` }} />
          {!compact && target.severity[s]}
        </span>
      ))}
    </span>
  );
}

/** The side menu "inside" one client: back to all tenants, the client, and its targets
 *  with their state and open findings, like opening a folder. */
export default function TenantSidebar({
  tenantId,
  activeTargetId,
  onDashboard,
  activeView,
  rail,
  onBack,
  onOpenTarget,
  onNewTarget,
}: {
  tenantId: string;
  activeTargetId: string | null;
  activeView: "dashboard" | "targets" | "new-target" | "target";
  onDashboard: (tab: "dashboard" | "targets") => void;
  rail: boolean;
  onBack: () => void;
  onOpenTarget: (id: string) => void;
  onNewTarget: () => void;
}) {
  const [tenant, setTenant] = useState<Tenant | null>(null);
  const [targets, setTargets] = useState<Target[] | null>(null);
  const [query, setQuery] = useState("");

  useEffect(() => {
    let alive = true;
    const load = () => {
      api.tenant(tenantId).then((t) => alive && setTenant(t)).catch(() => undefined);
      api.targets(tenantId).then((ts) => alive && setTargets(ts)).catch(() => undefined);
    };
    load();
    const timer = setInterval(load, 5000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [tenantId]);

  const words = query.toLowerCase().split(/\s+/).filter(Boolean);
  const shown = (targets ?? [])
    .filter((t) => !words.length || words.every((w) => `${t.name} ${t.scope.join(" ")}`.toLowerCase().includes(w)))
    .sort((a, b) => Number(b.active) - Number(a.active) || a.name.localeCompare(b.name));
  const running = (targets ?? []).filter((t) => t.active && !t.paused).length;
  const paused = (targets ?? []).filter((t) => t.paused).length;

  if (rail) {
    return (
      <div className="flex flex-1 flex-col items-center gap-1.5 overflow-y-auto">
        <button
          onClick={onBack}
          title="Back to all tenants"
          aria-label="Back to all tenants"
          className="grid h-9 w-9 place-items-center rounded-lg border border-line-strong text-slate-300 hover:border-bolt/60 hover:text-bolt-bright"
        >
          <ArrowLeft className="h-4 w-4" />
        </button>
        <button
          onClick={() => onDashboard("dashboard")}
          title={`${tenant?.name ?? "Tenant"} dashboard`}
          aria-label={`${tenant?.name ?? "Tenant"} dashboard`}
          className={cx(
            "mt-2 grid h-9 w-9 place-items-center rounded-lg font-display text-sm font-bold",
            activeView === "dashboard" || activeView === "targets" ? "bg-bolt/15 text-bolt-bright" : "bg-raise text-slate-200 hover:text-white"
          )}
        >
          {(tenant?.name ?? "?").slice(0, 1).toUpperCase()}
        </button>
        <div className="my-1 w-8 border-t border-line" />
        {shown.map((t) => {
          const st = targetState(t);
          return (
            <button
              key={t.id}
              onClick={() => onOpenTarget(t.id)}
              title={`${t.name}: ${st.label}`}
              aria-label={`${t.name}, ${st.label}`}
              aria-current={t.id === activeTargetId ? "page" : undefined}
              className={cx(
                "relative grid h-9 w-9 place-items-center rounded-lg font-display text-[11px] font-semibold",
                t.id === activeTargetId ? "bg-bolt/15 text-bolt-bright ring-1 ring-bolt/50" : "text-slate-400 hover:bg-white/[0.05] hover:text-white"
              )}
            >
              {t.name.slice(0, 2)}
              <span className="absolute -right-0.5 -top-0.5">{st.live ? <span className="senko-live" /> : <span className={cx("block h-1.5 w-1.5 rounded-full", st.dot)} />}</span>
            </button>
          );
        })}
        <button
          onClick={onNewTarget}
          title="Add target"
          aria-label="Add target"
          className="mt-1 grid h-9 w-9 place-items-center rounded-lg border border-dashed border-line-strong text-slate-500 hover:border-bolt/60 hover:text-bolt-bright"
        >
          <Plus className="h-4 w-4" />
        </button>
      </div>
    );
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <button
        onClick={onBack}
        className="group mb-3 flex h-9 w-full items-center gap-2 rounded-lg border border-line-strong bg-raise/50 px-3 font-display text-[13px] font-semibold text-slate-300 hover:border-bolt/60 hover:text-bolt-bright"
      >
        <ArrowLeft className="h-4 w-4 transition-transform group-hover:-translate-x-0.5" />
        Back to all tenants
      </button>

      <div className="mb-3 rounded-xl border border-line bg-panel px-3 py-3">
        <div className="flex items-center gap-2.5">
          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-bolt/40 bg-bolt/10 text-bolt">
            <Building2 className="h-4 w-4" />
          </span>
          <div className="min-w-0">
            <p className="line-clamp-2 font-display text-[15px] font-semibold leading-snug text-white [overflow-wrap:anywhere]" title={tenant?.name}>
              {tenant?.name ?? "…"}
            </p>
            <p className="text-[11px] leading-snug text-slate-500">
              {targets ? plural(targets.length, "target") : "…"}
              {running > 0 && <span className="text-bolt-bright">, {running} running</span>}
              {paused > 0 && <span className="text-violet-300">, {paused} paused</span>}
            </p>
          </div>
        </div>
        <div className="mt-2.5 grid grid-cols-2 gap-1">
          {(
            [
              ["dashboard", "Dashboard", LayoutDashboard],
              ["targets", "All targets", Search],
            ] as const
          ).map(([id, label, Icon]) => (
            <button
              key={id}
              onClick={() => onDashboard(id)}
              aria-current={activeView === id ? "page" : undefined}
              className={cx(
                "flex items-center justify-center gap-1.5 rounded-md py-1.5 text-[12px] font-medium",
                activeView === id ? "bg-bolt/15 text-bolt-bright" : "text-slate-400 hover:bg-white/[0.05] hover:text-white"
              )}
            >
              <Icon className="h-3.5 w-3.5" /> {label}
            </button>
          ))}
        </div>
      </div>

      <div className="mb-1.5 flex items-center justify-between px-1">
        <p className="text-[11px] font-medium text-slate-500">Targets</p>
        <button onClick={onNewTarget} className="inline-flex items-center gap-1 rounded px-1 text-[11px] font-medium text-bolt hover:text-bolt-bright" title="Add target">
          <Plus className="h-3 w-3" /> Add
        </button>
      </div>
      {(targets?.length ?? 0) > 6 && (
        <input
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          placeholder="Filter targets"
          aria-label="Filter targets"
          className="mb-2 h-8 w-full rounded-md border border-line-strong bg-ink/70 px-2.5 text-[12px] text-slate-200 placeholder:text-slate-600 focus:border-bolt focus:outline-none"
        />
      )}
      <ul className="-mx-1 min-h-0 flex-1 space-y-0.5 overflow-y-auto px-1" aria-label="Targets of this tenant">
        {!targets && [0, 1, 2].map((i) => <li key={i} className="senko-skeleton my-1 h-11 rounded-lg" />)}
        {targets && !shown.length && <li className="px-2 py-3 text-xs text-slate-500">{targets.length ? "No target matches." : "No targets yet."}</li>}
        {shown.map((t) => {
          const st = targetState(t);
          const on = t.id === activeTargetId;
          return (
            <li key={t.id}>
              <button
                onClick={() => onOpenTarget(t.id)}
                aria-current={on ? "page" : undefined}
                title={`${t.name}: ${st.label}`}
                className={cx(
                  "relative flex w-full items-start gap-2.5 rounded-lg px-2.5 py-2 text-left",
                  on ? "bg-bolt/10" : "hover:bg-white/[0.04]"
                )}
              >
                {on && <span aria-hidden className="absolute -left-1 top-2 bottom-2 w-[3px] rounded-r bg-bolt shadow-[0_0_10px_rgba(31,182,255,0.9)]" />}
                <span className="mt-[7px] shrink-0">{st.live ? <span className="senko-live" /> : <span className={cx("block h-1.5 w-1.5 rounded-full", st.dot)} />}</span>
                <span className="min-w-0 flex-1">
                  <span className={cx("block truncate font-display text-[13.5px] font-medium", on ? "text-bolt-bright" : "text-slate-200")}>{t.name}</span>
                  <span className="mt-0.5 flex items-center justify-between gap-2">
                    <span className={cx("truncate text-[11px]", st.live ? "text-bolt-bright" : "text-slate-500")}>{st.live ? "Running" : st.label.replace("Last run ", "")}</span>
                    <VulnDots target={t} />
                  </span>
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
