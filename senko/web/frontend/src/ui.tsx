import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ComponentType, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ArrowLeft, ChevronLeft, ChevronRight, ChevronsUpDown } from "lucide-react";
import type { Problem } from "./api";

export function cx(...parts: (string | false | null | undefined)[]): string {
  return parts.filter(Boolean).join(" ");
}

// Open overlays, oldest first: Escape closes only the one on top.
const openOverlays: { close: () => void }[] = [];

function onEscape(e: KeyboardEvent) {
  // A list inside the overlay (the model picker) may have used this Escape already.
  if (e.key !== "Escape" || e.defaultPrevented) return;
  openOverlays.at(-1)?.close();
}

/** "1 model", "2 models". */
export const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** The dark layer behind every drawer and dialog. It renders into <body>, so it always
 *  covers the whole screen: inside a page, that page's own animation, scroll position or
 *  stacking order could move it. Escape and a click on the dark area call `onClose`. */
export function Overlay({
  onClose,
  className,
  closeOnBackdrop = true,
  children,
}: {
  onClose: () => void;
  className?: string;
  closeOnBackdrop?: boolean;
  children: ReactNode;
}) {
  const close = useRef(onClose);
  useEffect(() => {
    close.current = onClose;
  });
  useEffect(() => {
    const entry = { close: () => close.current() };
    if (!openOverlays.length) window.addEventListener("keydown", onEscape);
    openOverlays.push(entry);
    return () => {
      openOverlays.splice(openOverlays.indexOf(entry), 1);
      if (!openOverlays.length) window.removeEventListener("keydown", onEscape);
    };
  }, []);
  // Only a press that also started on the dark area closes: dragging a text selection out does not.
  const pressed = useRef(false);
  return createPortal(
    <div
      className={cx("senko-overlay fixed inset-0", className)}
      onMouseDown={(e) => {
        pressed.current = e.target === e.currentTarget;
      }}
      onClick={(e) => {
        e.stopPropagation(); // React bubbles through the portal to the page underneath
        if (closeOnBackdrop && pressed.current && e.target === e.currentTarget) onClose();
      }}
    >
      {children}
    </div>,
    document.body,
  );
}

export function Card({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <div className={cx("rounded-xl border border-line bg-panel p-5", className)}>{children}</div>
  );
}

/** The top of every page: optional back link, title, a line of facts, actions on the right,
 *  and the charge rail underneath. Full width; actions wrap under the title on small screens. */
export function PageHeader({
  back,
  title,
  meta,
  actions,
  children,
  rail = true,
}: {
  rail?: boolean;
  back?: { label: ReactNode; onClick: () => void };
  title: ReactNode;
  meta?: ReactNode;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  return (
    <header className="space-y-3">
      {back && (
        <button onClick={back.onClick} className="group inline-flex items-center gap-1.5 text-[13px] text-slate-400 hover:text-bolt-bright">
          <ArrowLeft className="h-3.5 w-3.5 transition-transform group-hover:-translate-x-0.5" /> {back.label}
        </button>
      )}
      <div className="flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
        <div className="min-w-0">
          <h1 className="truncate text-[1.75rem] leading-tight text-white">{title}</h1>
          {meta && <div className="mt-1.5 text-sm text-slate-400">{meta}</div>}
        </div>
        {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
      </div>
      {children}
      {rail && <div className="senko-rail" aria-hidden />}
    </header>
  );
}

/** Joined export/link buttons: <div className={segGroup}><a className={segItem}>…</a></div> */
export const segGroup = "inline-flex h-9 items-stretch overflow-hidden rounded-lg border border-line-strong bg-raise/60 divide-x divide-line-strong";
export const segItem =
  "inline-flex items-center gap-1.5 px-3 font-display text-[13px] font-semibold text-slate-300 hover:bg-bolt/10 hover:text-bolt-bright active:scale-100";

/** A labelled fact for a one-line header strip (key, then value). */
export function Fact({ label, children, title }: { label: ReactNode; children: ReactNode; title?: string }) {
  return (
    <div className="flex min-w-0 items-baseline gap-1.5" title={title}>
      <dt className="shrink-0 text-xs text-slate-500">{label}</dt>
      <dd className="truncate font-display text-sm font-medium text-slate-100">{children}</dd>
    </div>
  );
}

export function Field({
  label,
  hint,
  problems,
  name,
  children,
}: {
  label: ReactNode;
  hint?: string;
  problems?: Problem[];
  name?: string;
  children: ReactNode;
}) {
  const errors = (problems ?? []).filter((p) => p.field === name);
  return (
    <label className="block space-y-1.5">
      <span className="text-[13px] font-medium text-slate-300">{label}</span>
      {children}
      {hint && errors.length === 0 && <span className="block text-xs text-slate-500 [overflow-wrap:anywhere]">{hint}</span>}
      {errors.map((e, i) => (
        <span key={i} className="block text-xs text-red-400">
          {e.message}
        </span>
      ))}
    </label>
  );
}

export const inputClass =
  "w-full rounded-lg border border-line-strong bg-ink/80 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-600 hover:border-slate-600 focus:border-bolt focus:outline-none focus:ring-1 focus:ring-bolt";

export function Button({
  children,
  onClick,
  kind = "primary",
  disabled,
  type = "button",
  title,
  size = "md",
}: {
  size?: "sm" | "md";
  children: ReactNode;
  onClick?: () => void;
  kind?: "primary" | "ghost" | "danger";
  disabled?: boolean;
  type?: "button" | "submit";
  title?: string;
}) {
  const styles = {
    primary: "bg-bolt text-[#021018] hover:bg-bolt-bright shadow-[0_0_0_1px_rgba(125,249,255,0.35),0_6px_22px_-6px_rgba(31,182,255,0.6)]",
    ghost: "border border-line-strong bg-raise/60 text-slate-200 hover:border-bolt/70 hover:bg-bolt/5 hover:text-bolt-bright",
    danger: "border border-red-500/40 text-red-300 hover:bg-red-500/10",
  }[kind];
  return (
    <button
      type={type}
      title={title}
      onClick={onClick}
      disabled={disabled}
      className={cx(
        "inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg font-display font-semibold tracking-[0.01em] transition-colors disabled:cursor-not-allowed disabled:opacity-40",
        size === "sm" ? "h-8 px-2.5 text-[13px]" : "h-9 px-3.5 text-sm",
        styles
      )}
    >
      {children}
    </button>
  );
}

const STATUS_STYLES: Record<string, string> = {
  running: "bg-bolt/15 text-bolt-bright border-bolt/40",
  queued: "bg-slate-500/10 text-slate-300 border-slate-500/30",
  stopping: "bg-amber-500/10 text-amber-300 border-amber-500/30",
  pausing: "bg-amber-500/10 text-amber-300 border-amber-500/30",
  paused: "bg-violet-500/10 text-violet-300 border-violet-500/30",
  completed: "bg-emerald-500/10 text-emerald-300 border-emerald-500/30",
  stopped: "bg-slate-500/10 text-slate-300 border-slate-500/30",
  failed: "bg-red-500/10 text-red-300 border-red-500/30",
  // Blackboard task / handoff / finding states
  pending: "bg-slate-500/10 text-slate-300 border-slate-500/30",
  in_progress: "bg-bolt/15 text-bolt-bright border-bolt/40",
  done: "bg-emerald-500/10 text-emerald-300 border-emerald-500/30",
  partial: "bg-amber-500/10 text-amber-300 border-amber-500/30",
  blocked: "bg-red-500/10 text-red-300 border-red-500/30",
  cancelled: "bg-slate-500/10 text-slate-500 border-slate-600/30",
  suspected: "bg-amber-500/10 text-amber-300 border-amber-500/30",
  reported: "bg-red-500/10 text-red-300 border-red-500/30",
  verified: "bg-emerald-500/10 text-emerald-300 border-emerald-500/30",
  false_positive: "bg-slate-500/10 text-slate-500 border-slate-600/30",
};

export function StatusPill({ status }: { status: string }) {
  return (
    <span
      className={cx(
        "inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium",
        STATUS_STYLES[status] ?? STATUS_STYLES.queued
      )}
    >
      {status.replace("_", " ")}
    </span>
  );
}

export function Toggle({ on, disabled, onChange }: { on: boolean; disabled?: boolean; onChange: (on: boolean) => void }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      disabled={disabled}
      onClick={() => onChange(!on)}
      className={cx(
        "relative h-5 w-9 shrink-0 rounded-full border transition-colors disabled:cursor-not-allowed disabled:opacity-50",
        on ? "border-bolt bg-bolt/70" : "border-line bg-ink"
      )}
    >
      <span
        className={cx(
          "absolute top-0.5 h-3.5 w-3.5 rounded-full bg-white transition-all",
          on ? "left-[18px]" : "left-0.5"
        )}
      />
    </button>
  );
}

export function ErrorBox({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <div className="rounded-lg border border-red-500/30 bg-red-500/5 px-3 py-2 text-sm text-red-300">
      {message}
    </div>
  );
}

export function toLines(value: string): string[] {
  return value
    .split(/[\n,]/)
    .map((s) => s.trim())
    .filter(Boolean);
}

/** Type to filter, click (or Enter) to pick. Free text is kept on blur when allowCustom. */
export function Combobox({
  value,
  options,
  onChange,
  placeholder,
  disabled,
  allowCustom = true,
}: {
  value: string;
  options: string[];
  onChange: (value: string) => void;
  placeholder?: string;
  disabled?: boolean;
  allowCustom?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState<string | null>(null);
  const [active, setActive] = useState(-1); // -1 = nothing picked out: Enter keeps the value
  const list = useRef<HTMLUListElement>(null);
  const q = (query ?? "").toLowerCase().trim();
  const shown = useMemo(() => {
    const words = q.split(/\s+/).filter(Boolean);
    return options.filter((o) => words.every((w) => o.toLowerCase().includes(w))).slice(0, 300);
  }, [options, q]);

  useEffect(() => {
    if (open) list.current?.children[active]?.scrollIntoView({ block: "nearest" });
  }, [open, active]);

  const show = () => {
    if (!open) setActive(shown.indexOf(value));
    setOpen(true);
  };
  const pick = (v: string) => {
    onChange(v);
    setQuery(null);
    setOpen(false);
  };

  return (
    <div className="relative">
      <input
        className={inputClass + " pr-8 font-mono"}
        value={query ?? value}
        disabled={disabled}
        placeholder={placeholder ?? (options.length ? `Type to search ${options.length} models` : "")}
        onFocus={(e) => {
          show();
          e.target.select();
        }}
        onClick={show}
        onChange={(e) => {
          setQuery(e.target.value);
          setOpen(true);
          setActive(0);
        }}
        onBlur={() => {
          if (query !== null && query.trim() && (allowCustom || options.includes(query.trim()))) onChange(query.trim());
          setQuery(null);
          setOpen(false);
        }}
        onKeyDown={(e) => {
          if (e.key === "ArrowDown") {
            e.preventDefault();
            if (open) setActive((a) => Math.min(a + 1, shown.length - 1));
            else show();
          } else if (e.key === "ArrowUp") {
            e.preventDefault();
            setActive((a) => Math.max(a - 1, 0));
          } else if (e.key === "Enter") {
            e.preventDefault();
            if (open && shown[active]) pick(shown[active]);
            else if (query?.trim() && allowCustom) pick(query.trim());
            else setOpen(false);
          } else if (e.key === "Escape" && open) {
            e.preventDefault(); // closes the list, not the drawer around it
            setQuery(null);
            setOpen(false);
          }
        }}
      />
      <ChevronsUpDown className="pointer-events-none absolute right-2.5 top-2.5 h-4 w-4 text-slate-500" />
      {open && !disabled && (
        <ul ref={list} className="absolute z-40 mt-1 max-h-72 w-full overflow-auto rounded-lg border border-line bg-ink py-1 shadow-xl">
          {shown.map((o, i) => (
            <li key={o}>
              <button
                type="button"
                onMouseDown={(e) => e.preventDefault()}
                onClick={() => pick(o)}
                onMouseMove={() => setActive(i)}
                className={cx(
                  "block w-full truncate px-3 py-1.5 text-left font-mono text-xs",
                  i === active ? "bg-bolt/15 text-bolt-bright" : o === value ? "text-white" : "text-slate-300"
                )}
              >
                {o}
              </button>
            </li>
          ))}
          {!shown.length && (
            <li className="px-3 py-1.5 text-xs text-slate-500">
              {allowCustom && q ? "No match. Press Enter to use this model id." : "No models."}
            </li>
          )}
        </ul>
      )}
    </div>
  );
}

export type TabItem<T extends string> = {
  id: T;
  label: ReactNode;
  icon?: ComponentType<{ className?: string }>;
  extra?: ReactNode;
};

/** A tab bar that scrolls sideways when it does not fit and slides its underline
 *  to the active tab (v0.9.0c). The active tab scrolls into view. */
export function TabBar<T extends string>({
  tabs,
  active,
  onPick,
  className,
}: {
  tabs: readonly TabItem<T>[];
  active: T;
  onPick: (id: T) => void;
  className?: string;
}) {
  const bar = useRef<HTMLDivElement>(null);
  const [line, setLine] = useState<{ left: number; width: number } | null>(null);
  // Which ends hide more tabs: they fade out so it is clear the bar scrolls.
  const [more, setMore] = useState({ left: false, right: false });
  const edges = () => {
    const el = bar.current;
    if (el) setMore({ left: el.scrollLeft > 2, right: el.scrollLeft + el.clientWidth < el.scrollWidth - 2 });
  };
  useLayoutEffect(() => {
    const place = () => {
      const el = bar.current?.querySelector<HTMLElement>(`[data-tab="${active}"]`);
      if (!el) return;
      setLine({ left: el.offsetLeft, width: el.offsetWidth });
      const box = bar.current!;
      if (el.offsetLeft < box.scrollLeft || el.offsetLeft + el.offsetWidth > box.scrollLeft + box.clientWidth) {
        box.scrollTo({ left: el.offsetLeft - 24, behavior: "smooth" });
      }
      edges();
    };
    place();
    const ro = new ResizeObserver(place);
    if (bar.current) ro.observe(bar.current);
    return () => ro.disconnect();
  }, [active, tabs.length]);
  const fade =
    more.left && more.right
      ? "[mask-image:linear-gradient(to_right,transparent,black_40px,black_calc(100%-40px),transparent)]"
      : more.right
        ? "[mask-image:linear-gradient(to_right,black_calc(100%-48px),transparent)]"
        : more.left
          ? "[mask-image:linear-gradient(to_right,transparent,black_48px)]"
          : "";
  const scroll = (dir: -1 | 1) => bar.current?.scrollBy({ left: dir * bar.current.clientWidth * 0.6, behavior: "smooth" });
  return (
    <div className="relative">
    <div
      ref={bar}
      role="tablist"
      onScroll={edges}
      className={cx("relative flex overflow-x-auto border-b border-line [scrollbar-width:none]", fade, className)}
    >
      {tabs.map((t) => (
        <button
          key={t.id}
          role="tab"
          aria-selected={t.id === active}
          data-tab={t.id}
          onClick={() => onPick(t.id)}
          className={cx(
            "inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap px-2.5 py-2.5 text-[14px] font-medium active:scale-100 xl:gap-2 2xl:px-3.5",
            t.id === active ? "text-white" : "text-slate-400 hover:text-slate-100"
          )}
        >
          {t.icon && <t.icon className={cx("h-4 w-4", t.id === active ? "text-bolt" : "text-slate-500")} />} {t.label}
          {t.extra}
        </button>
      ))}
      {line && (
        <span
          aria-hidden
          className="senko-tab-indicator pointer-events-none absolute bottom-0 left-0 h-0.5 bg-gradient-to-r from-bolt to-bolt-bright shadow-[0_0_10px_rgba(31,182,255,0.8)]"
          style={{ transform: `translateX(${line.left}px)`, width: line.width }}
        />
      )}
    </div>
    {/* Mouse users have no sideways scroll: an arrow at each end that hides tabs. */}
    {(["left", "right"] as const).map(
      (side) =>
        more[side] && (
          <button
            key={side}
            type="button"
            tabIndex={-1}
            aria-hidden
            title={side === "left" ? "Show earlier tabs" : "Show more tabs"}
            onClick={() => scroll(side === "left" ? -1 : 1)}
            className={cx(
              "absolute top-1/2 grid h-7 w-7 -translate-y-1/2 place-items-center rounded-full border border-line-strong bg-ink text-slate-300 hover:border-bolt/60 hover:text-bolt-bright",
              side === "left" ? "left-0" : "right-0"
            )}
          >
            {side === "left" ? <ChevronLeft className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
          </button>
        ),
    )}
    </div>
  );
}

/** A shimmering placeholder block while data loads (keeps the layout from jumping). */
export function Skeleton({ className }: { className?: string }) {
  return <div aria-hidden className={cx("senko-skeleton rounded-lg", className)} />;
}

/** Placeholder for a page header + a block of content. */
export function PageSkeleton({ blocks = 3 }: { blocks?: number }) {
  return (
    <div className="space-y-6" role="status" aria-label="Loading">
      <div className="space-y-3">
        <Skeleton className="h-4 w-40" />
        <Skeleton className="h-8 w-72" />
        <Skeleton className="h-14 w-full rounded-xl" />
      </div>
      <div className="grid gap-4 md:grid-cols-3">
        {Array.from({ length: blocks }, (_, i) => (
          <Skeleton key={i} className="h-32 rounded-xl" />
        ))}
      </div>
      <Skeleton className="h-64 w-full rounded-xl" />
    </div>
  );
}

/**
 * Branded empty state: a struck-corner frame with the bolt mark, a short title,
 * one line on what fills this space, and an optional next step.
 * `compact` drops the card frame for use inside an existing card.
 */
export function EmptyState({
  icon: Icon,
  title,
  children,
  action,
  compact = false,
  className,
}: {
  icon?: ComponentType<{ className?: string }>;
  title: string;
  children?: ReactNode;
  action?: ReactNode;
  compact?: boolean;
  className?: string;
}) {
  return (
    <div
      className={cx(
        "senko-empty relative flex flex-col items-center text-center",
        compact ? "gap-2 px-4 py-6" : "gap-3 rounded-xl border border-dashed border-line-strong bg-panel/60 px-6 py-10",
        className,
      )}
    >
      <div className="relative grid h-12 w-12 place-items-center rounded-lg border border-bolt/30 bg-bolt/[0.07] text-bolt-bright shadow-[0_0_24px_-6px_rgba(31,182,255,0.55)]">
        {Icon ? (
          <Icon className="h-5 w-5" />
        ) : (
          <svg viewBox="0 0 24 24" className="h-5 w-5" aria-hidden>
            <path d="M13.5 2 5 13.2h5.6L9.4 22 19 9.8h-5.7L13.5 2Z" fill="currentColor" />
          </svg>
        )}
      </div>
      <div className="max-w-md space-y-1">
        <p className="font-display text-[15px] font-semibold text-slate-100">{title}</p>
        {children && <div className="text-sm leading-relaxed text-slate-400">{children}</div>}
      </div>
      {action && <div className="pt-1">{action}</div>}
    </div>
  );
}
