import { useEffect, useState } from "react";
import { Boxes, Globe, KeyRound, Server } from "lucide-react";
import { api, ApiError, type AssetMap } from "./api";
import { SeverityBadge } from "./charts";
import { Card, ErrorBox, cx } from "./ui";

// Scoped asset map of a target (STEP 7C-2): what the agents mapped on the ONE system
// in scope, with findings per endpoint. Hosts outside Scope or inside Exclude are
// left out and only counted.

const METHOD_STYLES: Record<string, string> = {
  GET: "border-bolt/40 text-bolt-bright",
  POST: "border-emerald-400/40 text-emerald-300",
  PUT: "border-amber-400/40 text-amber-300",
  PATCH: "border-amber-400/40 text-amber-300",
  DELETE: "border-red-400/40 text-red-300",
};

export const VERIFY_LABELS: Record<string, { label: string; cls: string }> = {
  verified: { label: "verified", cls: "border-emerald-400/40 text-emerald-300" },
  false_positive: { label: "false positive", cls: "border-slate-500/40 text-slate-400 line-through" },
  reported: { label: "unverified", cls: "border-amber-400/40 text-amber-300" },
  // A Sentinel checked it and could not decide (v0.9.0a).
  unverified: { label: "unverified", cls: "border-amber-400/40 text-amber-300" },
  suspected: { label: "suspected", cls: "border-slate-500/40 text-slate-400" },
};

export function VerifyBadge({ status }: { status?: string }) {
  const style = VERIFY_LABELS[status ?? ""];
  if (!style) return null;
  return <span className={cx("shrink-0 rounded border px-1.5 py-0.5 text-[11px] uppercase", style.cls)}>{style.label}</span>;
}

export default function AssetsPanel({ targetId, live }: { targetId: string; live: boolean }) {
  const [map, setMap] = useState<AssetMap | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const load = () =>
      api
        .targetAssets(targetId)
        .then((m) => {
          setMap(m);
          setError(null);
        })
        .catch((e) => setError(e instanceof ApiError ? e.message : String(e)));
    load();
    if (!live) return;
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [targetId, live]);

  if (!map) return error ? <ErrorBox message={error} /> : <Card className="text-sm text-slate-500">Loading assets…</Card>;
  if (!map.hosts.length)
    return (
      <Card className="text-sm text-slate-400">
        No assets yet. Mission runs map the target's hosts, endpoints, parameters and technologies here as the agents record them.
      </Card>
    );

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-xl border border-line bg-panel px-4 py-3 text-sm text-slate-300">
        <span>
          <b className="text-white">{map.counts.hosts}</b> host{map.counts.hosts === 1 ? "" : "s"}
        </span>
        <span>
          <b className="text-white">{map.counts.endpoints}</b> endpoints
        </span>
        <span>
          <b className="text-white">{map.counts.findings}</b> findings
        </span>
        <span className="text-slate-500">from {map.runs} run{map.runs === 1 ? "" : "s"}</span>
        {map.ignored.count > 0 && (
          <span className="ml-auto text-xs text-slate-500" title={map.ignored.samples.join("\n")}>
            {map.ignored.count} out-of-scope item{map.ignored.count === 1 ? "" : "s"} left out
          </span>
        )}
      </div>
      {map.hosts.map((h) => (
        <section key={h.host} className="overflow-hidden rounded-xl border border-line bg-panel">
          <header className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3">
            <Globe className="h-4 w-4 text-bolt-bright" />
            <span className="font-mono text-sm text-white">{h.host}</span>
            {h.tech.map((t) => (
              <span key={t} className="inline-flex items-center gap-1 rounded border border-line px-1.5 py-0.5 text-[11px] text-slate-300">
                <Boxes className="h-3 w-3" /> {t}
              </span>
            ))}
            {h.services.map((t) => (
              <span key={t} className="inline-flex items-center gap-1 rounded border border-line px-1.5 py-0.5 text-[11px] text-slate-300">
                <Server className="h-3 w-3" /> {t}
              </span>
            ))}
            {h.accounts > 0 && (
              <span className="inline-flex items-center gap-1 text-[11px] text-emerald-300">
                <KeyRound className="h-3 w-3" /> {h.accounts} account{h.accounts === 1 ? "" : "s"}
              </span>
            )}
          </header>
          {h.endpoints.map((e) => (
            <div key={e.path} className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-2 last:border-b-0">
              <span className="flex w-28 shrink-0 gap-1">
                {e.methods.map((m) => (
                  <span key={m} className={cx("rounded border px-1 font-mono text-[10px]", METHOD_STYLES[m] ?? "border-line text-slate-400")}>
                    {m}
                  </span>
                ))}
              </span>
              <span className="min-w-0 flex-1 font-mono text-sm text-slate-200 max-md:order-last max-md:basis-full max-md:break-all md:truncate" title={e.path}>
                {e.path}
              </span>
              {e.params.length > 0 && <span className="font-mono text-xs text-slate-500 max-md:order-last max-md:basis-full max-md:break-all md:truncate">{e.params.join(", ")}</span>}
              {e.findings.map((f, i) => (
                <span key={i} className="inline-flex items-center gap-1.5" title={f.title}>
                  <SeverityBadge severity={f.severity} />
                  <VerifyBadge status={f.status} />
                </span>
              ))}
            </div>
          ))}
        </section>
      ))}
    </div>
  );
}
