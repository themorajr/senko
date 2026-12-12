import { useCallback, useEffect, useState } from "react";
import { Globe, Search, ShieldAlert, X } from "lucide-react";
import { api, type Run, type TrafficPage, type TrafficRequest } from "./api";
import { Card, ErrorBox, StatusPill, cx, inputClass } from "./ui";
import { AttachToFinding } from "./Evidence";

const ACTIVE = new Set(["queued", "running", "stopping", "pausing", "paused"]);
const PAGE = 200;
const STATUS_STYLE: Record<string, string> = {
  "2xx": "text-emerald-300",
  "3xx": "text-bolt-bright",
  "4xx": "text-amber-300",
  "5xx": "text-red-300",
  "1xx": "text-slate-300",
  none: "text-slate-500",
};

function size(n: number | null): string {
  if (n == null) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} kB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

/** Traffic tab (STEP 8): every HTTP request a run's agents sent through the sandbox proxy. */
export default function TrafficPanel({
  targetId,
  runs,
  runId,
  onPickRun,
}: {
  targetId: string;
  runs: Run[];
  runId?: string;
  onPickRun: (id: string | undefined) => void;
}) {
  const shown = runId ?? runs.find((r) => r.started_at)?.id;
  const run = runs.find((r) => r.id === shown);
  const live = !!run && ACTIVE.has(run.status);
  const [q, setQ] = useState("");
  const [method, setMethod] = useState("");
  const [status, setStatus] = useState("");
  const [scope, setScope] = useState("");
  const [limit, setLimit] = useState(PAGE);
  const [page, setPage] = useState<TrafficPage | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState<string | null>(null);

  const load = useCallback(() => {
    if (!shown) return;
    api
      .traffic(shown, { q, method, status, scope, limit })
      .then((p) => {
        setPage(p);
        setError(null);
      })
      .catch((e) => setError(String(e.message ?? e)));
  }, [shown, q, method, status, scope, limit]);

  useEffect(() => {
    load();
    if (!live) return;
    const timer = setInterval(load, 4000);
    return () => clearInterval(timer);
  }, [load, live]);

  if (!shown) return <Card className="text-sm text-slate-500">No runs yet. Start a run: the HTTP requests its agents send show up here.</Card>;
  const s = page?.summary;

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-3 rounded-xl border border-line bg-panel px-4 py-3 text-sm">
        <select className={inputClass + " !w-auto"} value={shown} onChange={(e) => onPickRun(e.target.value)} aria-label="Run">
          {runs
            .filter((r) => r.started_at)
            .map((r) => (
              <option key={r.id} value={r.id}>
                {r.id.slice(4)} · {r.mode} · {r.status} · {new Date(r.created_at).toLocaleString()}
              </option>
            ))}
        </select>
        {run && <StatusPill status={run.status} />}
        {s && (
          <>
            <span className="text-slate-300">
              <b className="text-white">{s.total}</b> requests
            </span>
            <span className={cx("inline-flex items-center gap-1", s.out_of_scope ? "text-red-300" : "text-slate-500")}>
              <ShieldAlert className="h-4 w-4" /> {s.out_of_scope} out of scope
            </span>
            {Object.entries(s.status)
              .filter(([, n]) => n > 0)
              .map(([c, n]) => (
                <span key={c} className={cx("font-mono text-xs", STATUS_STYLE[c])}>
                  {c === "none" ? "no reply" : c} {n}
                </span>
              ))}
          </>
        )}
        {live && <span className="ml-auto text-xs text-slate-500">updates every 4 s</span>}
      </div>

      <div className="flex flex-wrap gap-2">
        <div className="relative min-w-[220px] flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-slate-500" />
          <input className={inputClass + " pl-8"} placeholder="Filter by URL" value={q} onChange={(e) => setQ(e.target.value)} />
        </div>
        <select className={inputClass + " !w-32"} value={method} onChange={(e) => setMethod(e.target.value)} aria-label="Method">
          <option value="">All methods</option>
          {Object.keys(s?.methods ?? {}).map((m) => (
            <option key={m} value={m}>
              {m}
            </option>
          ))}
        </select>
        <select className={inputClass + " !w-32"} value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status">
          <option value="">All status</option>
          {["2xx", "3xx", "4xx", "5xx", "none"].map((c) => (
            <option key={c} value={c}>
              {c === "none" ? "No reply" : c}
            </option>
          ))}
        </select>
        <select className={inputClass + " !w-36"} value={scope} onChange={(e) => setScope(e.target.value)} aria-label="Scope">
          <option value="">In and out of scope</option>
          <option value="in">In scope</option>
          <option value="out">Out of scope</option>
        </select>
      </div>

      <ErrorBox message={error} />
      {page && !page.ready && (
        <Card className="text-sm text-slate-500">
          {live
            ? "No traffic yet. Requests appear a few seconds after the agents send them."
            : "This run has no recorded traffic (runs from before v0.8.0, or the sandbox proxy was not available)."}
        </Card>
      )}

      {page && page.ready && (
        <div className="overflow-x-auto rounded-xl border border-line">
          <table className="w-full text-left text-sm">
            <thead className="bg-panel text-xs uppercase tracking-wide text-slate-500">
              <tr>
                <th className="px-3 py-2">Time</th>
                <th className="px-3 py-2">Method</th>
                <th className="px-3 py-2">URL</th>
                <th className="px-3 py-2">Status</th>
                <th className="px-3 py-2 text-right">Size</th>
                <th className="px-3 py-2 text-right">ms</th>
              </tr>
            </thead>
            <tbody>
              {page.requests.map((r) => (
                <tr
                  key={r.id}
                  onClick={() => setOpen(r.id)}
                  className={cx("cursor-pointer border-t border-line hover:bg-white/[0.03]", r.in_scope === false && "bg-red-500/[0.06]")}
                >
                  <td className="whitespace-nowrap px-3 py-1.5 font-mono text-xs text-slate-500">{r.at ? new Date(r.at).toLocaleTimeString() : ""}</td>
                  <td className="px-3 py-1.5 font-mono text-xs text-slate-300">{r.method}</td>
                  <td className="max-w-[520px] truncate px-3 py-1.5 font-mono text-xs text-slate-200" title={r.url}>
                    {r.in_scope === false && (
                      <span className="mr-1.5 rounded bg-red-500/20 px-1 text-[10px] font-semibold uppercase text-red-200">out of scope</span>
                    )}
                    {r.url}
                  </td>
                  <td className={cx("px-3 py-1.5 font-mono text-xs", STATUS_STYLE[r.status_class])}>{r.status ?? "-"}</td>
                  <td className="px-3 py-1.5 text-right font-mono text-xs text-slate-400">{size(r.length)}</td>
                  <td className="px-3 py-1.5 text-right font-mono text-xs text-slate-500">{r.ms ?? ""}</td>
                </tr>
              ))}
              {!page.requests.length && (
                <tr>
                  <td colSpan={6} className="px-3 py-4 text-center text-sm text-slate-500">
                    Nothing matches the filter.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
          {page.matched > page.requests.length && (
            <button className="w-full border-t border-line py-2 text-sm text-bolt hover:bg-white/[0.03]" onClick={() => setLimit((n) => n + PAGE)}>
              Show more ({page.matched - page.requests.length} left)
            </button>
          )}
        </div>
      )}

      {s && s.hosts.length > 0 && (
        <Card>
          <p className="mb-2 flex items-center gap-1.5 text-xs font-semibold uppercase tracking-wide text-slate-400">
            <Globe className="h-3.5 w-3.5" /> Hosts
          </p>
          <div className="flex flex-wrap gap-2">
            {s.hosts.map((h) => (
              <button key={h.host} onClick={() => setQ(h.host)} className="rounded border border-line px-2 py-0.5 font-mono text-xs text-slate-300 hover:border-bolt">
                {h.host} <span className="text-slate-500">{h.count}</span>
              </button>
            ))}
          </div>
        </Card>
      )}

      {open && <RequestDrawer targetId={targetId} runId={shown} requestId={open} onClose={() => setOpen(null)} />}
    </div>
  );
}

function RequestDrawer({ targetId, runId, requestId, onClose }: { targetId: string; runId: string; requestId: string; onClose: () => void }) {
  const [req, setReq] = useState<TrafficRequest | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.trafficRequest(runId, requestId).then(setReq).catch((e) => setError(String(e.message ?? e)));
  }, [runId, requestId]);

  return (
    <div className="senko-overlay fixed inset-0 z-50 flex justify-end bg-black/60" onClick={onClose}>
      <aside className="h-full w-full max-w-3xl overflow-y-auto border-l border-line bg-ink p-6" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <p className="font-mono text-xs text-slate-500">
              {req?.method} · {req?.status ?? "no reply"} · {req?.at && new Date(req.at).toLocaleString()}
            </p>
            <h2 className="mt-1 break-all font-mono text-sm text-white">{req?.url ?? "Loading…"}</h2>
            {req?.in_scope === false && <p className="mt-1 text-xs text-red-300">Outside the target's scope.</p>}
          </div>
          <button onClick={onClose} className="rounded p-1 text-slate-400 hover:bg-white/5 hover:text-white" aria-label="Close">
            <X className="h-5 w-5" />
          </button>
        </div>
        <ErrorBox message={error} />
        {req && !req.raw && <p className="mt-6 text-sm text-slate-500">The raw request was not recorded (the recorder copies at most 60 raw requests every 4 seconds).</p>}
        {req?.raw && (
          <div className="mt-5 space-y-4">
            {(["request", "response"] as const).map((part) => (
              <section key={part}>
                <h3 className="mb-1.5 text-xs font-semibold uppercase tracking-wide text-bolt">{part}</h3>
                <pre className="max-h-[60vh] overflow-auto whitespace-pre-wrap break-all rounded-lg border border-line bg-panel p-3 font-mono text-xs text-slate-200">
                  {req.raw?.[part] || "(empty)"}
                </pre>
              </section>
            ))}
          </div>
        )}
        {req?.raw && <AttachToFinding targetId={targetId} runId={runId} requestId={requestId} />}
      </aside>
    </div>
  );
}
