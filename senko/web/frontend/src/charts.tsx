import { useLayoutEffect, useRef, useState } from "react";
import { SEVERITIES, type Severity, type SeverityCounts } from "./api";
import { cx } from "./ui";

/** Severity is a status scale: fixed colors, always shown with a text label. */
export const SEV_COLOR: Record<Severity, string> = {
  critical: "#ff4d6d",
  high: "#ff8a3d",
  medium: "#f5c542",
  low: "#1fb6ff",
  info: "#64748b",
};

export const SEV_LABEL: Record<Severity, string> = {
  critical: "Critical",
  high: "High",
  medium: "Medium",
  low: "Low",
  info: "Info",
};

export function SeverityBadge({ severity }: { severity: Severity }) {
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-full border border-line bg-black/40 px-2 py-0.5 text-xs font-medium text-slate-200"
    >
      <span className="h-2 w-2 rounded-full" style={{ background: SEV_COLOR[severity] }} />
      {SEV_LABEL[severity]}
    </span>
  );
}

export function SeverityChips({ counts, hideZero = true }: { counts: SeverityCounts; hideZero?: boolean }) {
  const items = SEVERITIES.filter((s) => !hideZero || counts[s] > 0);
  if (!items.length) return <span className="text-xs text-slate-500">No findings</span>;
  return (
    <span className="inline-flex flex-wrap gap-1.5">
      {items.map((s) => (
        <span key={s} className="inline-flex items-center gap-1 text-xs text-slate-300" title={`${SEV_LABEL[s]}: ${counts[s]}`}>
          <span className="h-2 w-2 rounded-sm" style={{ background: SEV_COLOR[s] }} />
          {counts[s]}
        </span>
      ))}
    </span>
  );
}

export function Legend() {
  return (
    <div className="flex flex-wrap gap-3 text-xs text-slate-400">
      {SEVERITIES.map((s) => (
        <span key={s} className="inline-flex items-center gap-1.5">
          <span className="h-2.5 w-2.5 rounded-sm" style={{ background: SEV_COLOR[s] }} />
          {SEV_LABEL[s]}
        </span>
      ))}
    </div>
  );
}

/** One horizontal bar per severity, labelled with its count. */
export function SeverityBars({ counts }: { counts: SeverityCounts }) {
  const max = Math.max(1, ...SEVERITIES.map((s) => counts[s]));
  return (
    <div className="space-y-2.5">
      {SEVERITIES.map((s) => (
        <div key={s} className="grid grid-cols-[72px_1fr_36px] items-center gap-3 text-sm" title={`${SEV_LABEL[s]}: ${counts[s]}`}>
          <span className="text-slate-400">{SEV_LABEL[s]}</span>
          <div className="h-2.5 rounded-full bg-white/5">
            <div
              className="h-2.5 rounded-full transition-all"
              style={{ width: `${(counts[s] / max) * 100}%`, background: SEV_COLOR[s], minWidth: counts[s] ? 6 : 0 }}
            />
          </div>
          <span className="text-right font-mono text-slate-200">{counts[s]}</span>
        </div>
      ))}
    </div>
  );
}

/** Horizontal stacked bars (one per target) split by severity. */
export function StackedRows({
  rows,
  onOpen,
}: {
  rows: { id: string; name: string; severity: SeverityCounts }[];
  onOpen?: (id: string) => void;
}) {
  const total = (c: SeverityCounts) => SEVERITIES.reduce((n, s) => n + c[s], 0);
  const max = Math.max(1, ...rows.map((r) => total(r.severity)));
  if (!rows.length) return <p className="text-sm text-slate-500">No findings yet.</p>;
  return (
    <div className="space-y-2.5">
      {rows.map((r) => (
        <button
          key={r.id}
          onClick={() => onOpen?.(r.id)}
          className="grid w-full grid-cols-[minmax(0,140px)_1fr_36px] items-center gap-3 text-left text-sm hover:text-white"
        >
          <span className="truncate text-slate-300">{r.name}</span>
          <div className="flex h-3 gap-[2px]" style={{ width: `${(total(r.severity) / max) * 100}%` }}>
            {SEVERITIES.filter((s) => r.severity[s] > 0).map((s) => (
              <div
                key={s}
                title={`${SEV_LABEL[s]}: ${r.severity[s]}`}
                className="h-3 first:rounded-l last:rounded-r"
                style={{ flex: r.severity[s], background: SEV_COLOR[s] }}
              />
            ))}
          </div>
          <span className="text-right font-mono text-slate-200">{total(r.severity)}</span>
        </button>
      ))}
    </div>
  );
}

type Day = { date: string; runs: number } & SeverityCounts;

/** Findings per day as stacked columns, with a hover readout. */
export function Timeline({ days }: { days: Day[] }) {
  const [hover, setHover] = useState<number | null>(null);
  const totals = days.map((d) => SEVERITIES.reduce((n, s) => n + d[s], 0));
  const max = Math.max(1, ...totals);
  const height = 180;
  const active = hover === null ? null : days[hover];
  return (
    <div>
      <div className="mb-2 h-5 text-xs text-slate-400">
        {active ? (
          <span>
            <span className="text-slate-200">{new Date(active.date).toLocaleDateString()}</span> ·{" "}
            {totals[hover!]} findings · {active.runs} runs
            {SEVERITIES.filter((s) => active[s]).map((s) => ` · ${SEV_LABEL[s]} ${active[s]}`).join("")}
          </span>
        ) : (
          <span>Hover a day for details</span>
        )}
      </div>
      <div className="relative flex items-end gap-[3px] border-b border-line" style={{ height }} onMouseLeave={() => setHover(null)}>
        {[0.5, 1].map((f) => (
          <div key={f} className="pointer-events-none absolute inset-x-0 border-t border-dashed border-white/5" style={{ bottom: height * f }} />
        ))}
        {days.map((d, i) => (
          <div
            key={d.date}
            onMouseEnter={() => setHover(i)}
            className={cx("flex h-full flex-1 flex-col justify-end", hover === i && "bg-white/5")}
          >
            <div className="flex flex-col-reverse gap-[2px]">
              {SEVERITIES.slice()
                .reverse()
                .filter((s) => d[s] > 0)
                .map((s) => (
                  <div key={s} style={{ height: Math.max(3, (d[s] / max) * (height - 8)), background: SEV_COLOR[s] }} className="rounded-[2px]" />
                ))}
            </div>
          </div>
        ))}
      </div>
      <div className="mt-1 flex justify-between text-[11px] text-slate-500">
        <span>{days[0] && new Date(days[0].date).toLocaleDateString()}</span>
        <span>max {max}/day</span>
        <span>{days.length > 0 && new Date(days[days.length - 1].date).toLocaleDateString()}</span>
      </div>
    </div>
  );
}

export function StatTile({ label, value, sub, accent }: { label: string; value: string | number; sub?: string; accent?: boolean }) {
  return (
    <div className={cx("relative overflow-hidden rounded-xl border bg-panel px-5 py-4", accent ? "border-bolt/35" : "border-line")}>
      {accent && <span aria-hidden className="absolute inset-y-0 left-0 w-[3px] bg-bolt shadow-[0_0_12px_rgba(31,182,255,0.9)]" />}
      <p className="text-[13px] text-slate-400">{label}</p>
      <p className={cx("mt-1 font-display text-[2.1rem] font-semibold leading-none", accent ? "text-bolt-bright" : "text-white")}>{value}</p>
      {sub && <p className="mt-2 text-xs text-slate-500">{sub}</p>}
    </div>
  );
}

/** One thin stacked bar of severity counts (empty = a quiet track). */
export function SeverityStrip({ counts, className }: { counts: SeverityCounts; className?: string }) {
  const items = SEVERITIES.filter((s) => counts[s] > 0);
  return (
    <div className={cx("flex h-1.5 gap-[2px] overflow-hidden rounded-full bg-white/[0.05]", className)} aria-hidden>
      {items.map((s) => (
        <div key={s} style={{ flex: counts[s], background: SEV_COLOR[s] }} />
      ))}
    </div>
  );
}

/** Findings reported over time: the per-day reports summed up, stacked by severity
 *  (Critical at the bottom). Hover a day for its numbers. */
export function TrendArea({ days, height = 200 }: { days: Day[]; height?: number }) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(600);
  const [hover, setHover] = useState<number | null>(null);
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setWidth(el.clientWidth));
    ro.observe(el);
    setWidth(el.clientWidth);
    return () => ro.disconnect();
  }, []);
  if (!days.length) return null;
  // Running totals per severity.
  const run = Object.fromEntries(SEVERITIES.map((s) => [s, 0])) as SeverityCounts;
  const cum = days.map((d) => {
    for (const s of SEVERITIES) run[s] += d[s];
    return { date: d.date, ...run };
  });
  const total = (c: SeverityCounts) => SEVERITIES.reduce((n, s) => n + c[s], 0);
  const max = Math.max(1, ...cum.map(total));
  const padTop = 8;
  const h = height - padTop;
  const x = (i: number) => (days.length === 1 ? width / 2 : (i / (days.length - 1)) * width);
  const y = (v: number) => padTop + h - (v / max) * h;
  // Stack from the bottom: critical first.
  const layers = SEVERITIES.map((s, li) => {
    const below = (c: SeverityCounts) => SEVERITIES.slice(0, li).reduce((n, k) => n + c[k], 0);
    const top = cum.map((c, i) => `${x(i)},${y(below(c) + c[s])}`);
    const bottom = cum.map((c, i) => `${x(i)},${y(below(c))}`).reverse();
    return { s, d: `M${top.join("L")}L${bottom.join("L")}Z`, line: `M${top.join("L")}` };
  });
  const active = hover === null ? null : cum[hover];
  return (
    <div>
      <div className="mb-2 flex h-5 flex-wrap items-center gap-x-3 text-xs text-slate-400">
        {active ? (
          <>
            <span className="text-slate-200">{new Date(active.date).toLocaleDateString()}</span>
            <span>{total(active)} reported</span>
            {SEVERITIES.filter((s) => active[s]).map((s) => (
              <span key={s} className="inline-flex items-center gap-1">
                <span className="h-2 w-2 rounded-sm" style={{ background: SEV_COLOR[s] }} /> {SEV_LABEL[s]} {active[s]}
              </span>
            ))}
          </>
        ) : (
          <span>
            {total(cum[cum.length - 1])} reported in the last {days.length} days. Hover the chart for any day.
          </span>
        )}
      </div>
      <div ref={box} className="relative" style={{ height }} onMouseLeave={() => setHover(null)}>
        <svg width={width} height={height} className="block overflow-visible" role="img" aria-label="Findings reported over time by severity">
          {[0.5, 1].map((f) => (
            <line key={f} x1={0} x2={width} y1={y(max * f)} y2={y(max * f)} stroke="rgba(255,255,255,0.05)" strokeDasharray="3 4" />
          ))}
          <line x1={0} x2={width} y1={y(0)} y2={y(0)} stroke="#1a2433" />
          {layers.map((l) => (
            <g key={l.s}>
              <path d={l.d} fill={SEV_COLOR[l.s]} fillOpacity={0.22} />
              <path d={l.line} fill="none" stroke={SEV_COLOR[l.s]} strokeWidth={2} strokeLinejoin="round" />
            </g>
          ))}
          {active && hover !== null && (
            <line x1={x(hover)} x2={x(hover)} y1={padTop} y2={y(0)} stroke="#7df9ff" strokeOpacity={0.5} strokeDasharray="2 3" />
          )}
        </svg>
        {/* Hit targets: one invisible column per day, wider than any mark. */}
        <div className="absolute inset-0 flex">
          {days.map((d, i) => (
            <div key={d.date} className="h-full flex-1" onMouseEnter={() => setHover(i)} />
          ))}
        </div>
      </div>
      <div className="mt-1 flex justify-between text-[11px] text-slate-500">
        <span>{new Date(days[0].date).toLocaleDateString()}</span>
        <span>{new Date(days[days.length - 1].date).toLocaleDateString()}</span>
      </div>
    </div>
  );
}

const SEV_SHORT: Record<Severity, string> = { critical: "Crit", high: "High", medium: "Med", low: "Low", info: "Info" };

/** Targets x severity: each cell's blue deepens with its count of open findings.
 *  The number is always printed, so the colour is never the only cue. */
export function SeverityHeatmap({
  rows,
  onOpen,
}: {
  rows: { id: string; name: string; severity: SeverityCounts; active?: boolean }[];
  onOpen?: (id: string) => void;
}) {
  if (!rows.length) return <p className="text-sm text-slate-500">No targets yet.</p>;
  const max = Math.max(1, ...rows.flatMap((r) => SEVERITIES.map((s) => r.severity[s])));
  const sum = (c: SeverityCounts) => SEVERITIES.reduce((n, s) => n + c[s], 0);
  const sorted = [...rows].sort((a, b) => {
    for (const s of SEVERITIES) if (b.severity[s] !== a.severity[s]) return b.severity[s] - a.severity[s];
    return a.name.localeCompare(b.name);
  });
  return (
    <div className="@container overflow-x-auto">
      <table className="w-full min-w-[430px] border-separate border-spacing-[3px] text-sm">
        <thead>
          <tr>
            <th className="w-[38%] pb-1 text-left text-[11px] font-medium text-slate-500">Target</th>
            {SEVERITIES.map((s) => (
              <th key={s} title={SEV_LABEL[s]} className="pb-1 text-[11px] font-medium text-slate-400">
                <span className="inline-flex items-center gap-1">
                  <span className="h-2 w-2 rounded-full" style={{ background: SEV_COLOR[s] }} />
                  <span className="hidden @xl:inline">{SEV_LABEL[s]}</span>
                  <span className="@xl:hidden">{SEV_SHORT[s]}</span>
                </span>
              </th>
            ))}
            <th className="pb-1 text-right text-[11px] font-medium text-slate-500">Total</th>
          </tr>
        </thead>
        <tbody>
          {sorted.map((r) => (
            <tr key={r.id} className="group cursor-pointer" onClick={() => onOpen?.(r.id)}>
              <td className="max-w-0 pr-2 text-slate-300 group-hover:text-white" title={r.name}>
                <span className="flex min-w-0 items-center gap-2">
                  {r.active && <span className="senko-live shrink-0" title="Running" />}
                  <span className="truncate">{r.name}</span>
                </span>
              </td>
              {SEVERITIES.map((s) => {
                const n = r.severity[s];
                const a = n ? 0.12 + 0.68 * (n / max) : 0;
                return (
                  <td
                    key={s}
                    title={`${r.name}: ${n} ${SEV_LABEL[s]}`}
                    className="h-9 rounded-[4px] text-center font-mono text-xs"
                    style={{
                      background: n ? `rgba(31,182,255,${a.toFixed(3)})` : "rgba(255,255,255,0.025)",
                      color: n ? (a > 0.5 ? "#021018" : "#e6edf3") : "#475569",
                    }}
                  >
                    {n || "·"}
                  </td>
                );
              })}
              <td className="pl-2 text-right font-mono text-slate-200">{sum(r.severity)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
