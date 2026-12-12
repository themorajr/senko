import { useEffect, useMemo, useRef, useState, type ComponentType } from "react";
import { Bell, BookOpen, Building2, CornerDownLeft, Crosshair, Search, Settings, Shield, ShieldCheck } from "lucide-react";
import { api, type Target, type Tenant } from "./api";
import { cx } from "./ui";

/** Where a palette entry leads. App.tsx turns it into a route. */
export type Jump =
  | { page: "tenants" | "skills" | "guards" | "notifications" | "settings" | "security" }
  | { page: "tenant"; id: string }
  | { page: "target"; id: string };

type Item = { key: string; label: string; hint: string; group: string; icon: ComponentType<{ className?: string }>; jump: Jump; live?: boolean };

const PAGES: Item[] = [
  { key: "p:tenants", label: "Tenants", hint: "All clients", group: "Pages", icon: Building2, jump: { page: "tenants" } },
  { key: "p:skills", label: "Skills", hint: "Agent playbooks", group: "Pages", icon: BookOpen, jump: { page: "skills" } },
  { key: "p:guards", label: "Guard templates", hint: "Scope-guard presets", group: "Pages", icon: ShieldCheck, jump: { page: "guards" } },
  { key: "p:settings", label: "LLM settings", hint: "Gateways, keys, models", group: "Pages", icon: Settings, jump: { page: "settings" } },
  { key: "p:notifications", label: "Notifications", hint: "Discord alerts", group: "Pages", icon: Bell, jump: { page: "notifications" } },
  { key: "p:security", label: "Security", hint: "Admin password", group: "Pages", icon: Shield, jump: { page: "security" } },
];

/** Ctrl/⌘ + K: type to jump to any page, tenant or target. */
export default function CommandPalette({ open, onClose, onJump }: { open: boolean; onClose: () => void; onJump: (j: Jump) => void }) {
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(0);
  const [data, setData] = useState<{ tenants: Tenant[]; targets: (Target & { tenantName: string })[] } | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLUListElement>(null);

  // Fresh tenants and targets every time it opens (they change while runs go on).
  useEffect(() => {
    if (!open) return;
    setQuery("");
    setActive(0);
    let alive = true;
    api
      .tenants()
      .then(async (tenants) => {
        const lists = await Promise.all(tenants.map((t) => api.targets(t.id).catch(() => [] as Target[])));
        if (alive) setData({ tenants, targets: lists.flatMap((ts, i) => ts.map((t) => ({ ...t, tenantName: tenants[i].name }))) });
      })
      .catch(() => alive && setData({ tenants: [], targets: [] }));
    requestAnimationFrame(() => input.current?.focus());
    return () => {
      alive = false;
    };
  }, [open]);

  const items = useMemo(() => {
    const all: Item[] = [
      ...(data?.targets ?? []).map((t) => ({
        key: `t:${t.id}`,
        label: t.name,
        hint: `${t.tenantName} · ${t.scope[0] ?? t.source_dir ?? ""}`,
        group: "Targets",
        icon: Crosshair,
        jump: { page: "target", id: t.id } as Jump,
        live: t.active,
      })),
      ...(data?.tenants ?? []).map((t) => ({
        key: `n:${t.id}`,
        label: t.name,
        hint: `${t.target_count} targets, ${t.finding_count} open findings`,
        group: "Tenants",
        icon: Building2,
        jump: { page: "tenant", id: t.id } as Jump,
        live: t.active_runs > 0,
      })),
      ...PAGES,
    ];
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    const hits = words.length ? all.filter((i) => words.every((w) => `${i.label} ${i.hint}`.toLowerCase().includes(w))) : all;
    return hits.slice(0, 60);
  }, [data, query]);

  useEffect(() => {
    list.current?.querySelector<HTMLElement>(`[data-i="${active}"]`)?.scrollIntoView({ block: "nearest" });
  }, [active]);

  if (!open) return null;
  const pick = (i: Item | undefined) => {
    if (!i) return;
    onClose();
    onJump(i.jump);
  };

  let lastGroup = "";
  return (
    <div className="senko-overlay fixed inset-0 z-50 flex items-start justify-center bg-black/60 p-4 pt-[12vh] backdrop-blur-sm" onClick={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Jump to"
        className="w-full max-w-xl overflow-hidden rounded-xl border border-line-strong bg-panel shadow-[0_24px_80px_-20px_rgba(31,182,255,0.35)]"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center gap-3 border-b border-line px-4">
          <Search className="h-4 w-4 shrink-0 text-bolt" aria-hidden />
          <input
            ref={input}
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActive(0);
            }}
            onKeyDown={(e) => {
              if (e.key === "ArrowDown") {
                e.preventDefault();
                setActive((a) => Math.min(a + 1, items.length - 1));
              } else if (e.key === "ArrowUp") {
                e.preventDefault();
                setActive((a) => Math.max(a - 1, 0));
              } else if (e.key === "Enter") {
                e.preventDefault();
                pick(items[active]);
              } else if (e.key === "Escape") onClose();
            }}
            placeholder="Jump to a target, tenant or page"
            aria-label="Search targets, tenants and pages"
            aria-controls="senko-palette-list"
            aria-activedescendant={items[active] ? `senko-pal-${active}` : undefined}
            className="h-12 w-full bg-transparent text-[15px] text-white placeholder:text-slate-500 focus:outline-none focus-visible:outline-none"
          />
          <kbd className="rounded border border-line-strong px-1.5 py-0.5 font-mono text-[11px] text-slate-500">Esc</kbd>
        </div>
        <ul ref={list} id="senko-palette-list" role="listbox" className="max-h-[52vh] overflow-y-auto p-2">
          {!data && <li className="px-3 py-6 text-center text-sm text-slate-500">Loading targets…</li>}
          {data && !items.length && <li className="px-3 py-6 text-center text-sm text-slate-500">Nothing matches “{query}”.</li>}
          {items.map((it, i) => {
            const header = it.group !== lastGroup;
            lastGroup = it.group;
            return (
              <li key={it.key}>
                {header && <p className="px-2.5 pb-1 pt-2 text-[11px] font-medium text-slate-500">{it.group}</p>}
                <button
                  id={`senko-pal-${i}`}
                  data-i={i}
                  role="option"
                  aria-selected={i === active}
                  onMouseMove={() => setActive(i)}
                  onClick={() => pick(it)}
                  className={cx(
                    "flex w-full items-center gap-3 rounded-lg px-2.5 py-2 text-left active:scale-100",
                    i === active ? "bg-bolt/10 text-white" : "text-slate-300"
                  )}
                >
                  <it.icon className={cx("h-4 w-4 shrink-0", i === active ? "text-bolt" : "text-slate-500")} />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-display text-sm font-medium">{it.label}</span>
                    <span className="block truncate text-xs text-slate-500">{it.hint}</span>
                  </span>
                  {it.live && <span className="senko-live" title="A run is working" />}
                  {i === active && <CornerDownLeft className="h-3.5 w-3.5 shrink-0 text-slate-500" aria-hidden />}
                </button>
              </li>
            );
          })}
        </ul>
        <div className="flex items-center gap-4 border-t border-line px-4 py-2 text-[11px] text-slate-500">
          <span><kbd className="font-mono">↑ ↓</kbd> move</span>
          <span><kbd className="font-mono">Enter</kbd> open</span>
          <span className="ml-auto">
            <kbd className="font-mono">Ctrl K</kbd> anywhere
          </span>
        </div>
      </div>
    </div>
  );
}
