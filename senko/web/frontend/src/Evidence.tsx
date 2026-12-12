import { useCallback, useEffect, useState } from "react";
import { FileCheck2, Link2Off, Paperclip } from "lucide-react";
import { api, ApiError, type EvidenceItem, type EvidenceRole, type Finding } from "./api";
import { Button, EmptyState, ErrorBox, cx, inputClass } from "./ui";

/** v0.9.0e: recorded requests that prove a finding (snapshots kept after a run is deleted). */

export const ROLE_LABELS: Record<EvidenceRole, string> = {
  baseline: "Baseline",
  proof: "Proof",
  verification: "Sentinel reproduction",
  supporting: "Supporting",
};

const ROLE_STYLES: Record<EvidenceRole, string> = {
  baseline: "border-slate-500/50 text-slate-300",
  proof: "border-bolt/60 text-bolt-bright",
  verification: "border-emerald-400/50 text-emerald-300",
  supporting: "border-line text-slate-400",
};

export function RoleBadge({ role }: { role: EvidenceRole }) {
  return (
    <span className={cx("rounded border px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide", ROLE_STYLES[role])}>
      {ROLE_LABELS[role]}
    </span>
  );
}

/** Small marker for finding lists: how many evidence links, and whether a proof is among them. */
export function EvidenceMark({ finding }: { finding: Finding }) {
  const ev = finding.evidence;
  if (!ev || ev.count === 0) {
    if (finding.proof_basis === "static") return <span className="text-[11px] text-slate-500" title="Found in source code">code</span>;
    return null;
  }
  const proven = (ev.roles ?? []).some((r) => r === "proof" || r === "verification");
  return (
    <span
      className={cx("inline-flex items-center gap-1 text-[11px]", proven ? "text-bolt-bright" : "text-slate-400")}
      title={`${ev.count} evidence request${ev.count === 1 ? "" : "s"}: ${(ev.roles ?? []).map((r) => ROLE_LABELS[r]).join(", ")}`}
    >
      <FileCheck2 className="h-3.5 w-3.5" />
      {ev.count}
    </span>
  );
}

function gaps(items: EvidenceItem[], finding: Finding): string[] {
  const roles = new Set(items.map((i) => i.role));
  const out: string[] = [];
  if (items.length === 0) {
    out.push(finding.proof_basis === "static" ? "No recorded request: this finding rests on source code only." : "No recorded request or response is attached.");
    return out;
  }
  if (!roles.has("proof") && !roles.has("verification")) out.push("No request that shows the issue (proof).");
  if (!roles.has("baseline")) out.push("No baseline request to compare with.");
  return out;
}

export function EvidenceSection({ targetId, finding }: { targetId: string; finding: Finding }) {
  const [items, setItems] = useState<EvidenceItem[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<string | null>(null);
  const fkey = finding.fkey ?? "";

  const load = useCallback(() => {
    if (!fkey) return;
    api
      .findingEvidence(targetId, fkey)
      .then((r) => setItems(r.evidence))
      .catch((e) => setError(e instanceof ApiError ? e.message : String(e)));
  }, [targetId, fkey]);
  useEffect(load, [load]);

  const unbind = (id: string) => {
    api
      .removeEvidence(id)
      .then(() => {
        setConfirm(null);
        load();
      })
      .catch((e) => setError(e instanceof ApiError ? e.message : String(e)));
  };

  if (!fkey) return null;
  const missing = items ? gaps(items, finding) : [];
  return (
    <section className="mt-6">
      <h3 className="mb-1.5 senko-eyebrow text-bolt">Evidence (recorded traffic)</h3>
      <ErrorBox message={error} />
      {!items && !error && <p className="text-sm text-slate-500">Loading…</p>}
      {items && items.length === 0 && (
        <p className="text-sm text-slate-500">
          None yet. Agents attach the requests they cite; you can attach one from the Traffic tab (open a request, then "Attach to finding").
        </p>
      )}
      <ol className="space-y-2">
        {items?.map((item, i) => (
          <li key={item.id} className="rounded-lg border border-line bg-panel p-3">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="font-mono text-slate-500">{i + 1}.</span>
              <RoleBadge role={item.role} />
              <span className="min-w-0 flex-1 break-all font-mono text-slate-200">
                {item.method} {item.url}
                {item.status != null && <span className="text-slate-400"> → {item.status}</span>}
              </span>
              {confirm === item.id ? (
                <span className="flex items-center gap-1">
                  <button className="rounded border border-red-500/40 px-2 py-0.5 text-red-300 hover:bg-red-500/10" onClick={() => unbind(item.id)}>
                    Unbind
                  </button>
                  <button className="px-1 text-slate-400 hover:text-white" onClick={() => setConfirm(null)}>
                    keep
                  </button>
                </span>
              ) : (
                <button className="text-slate-500 hover:text-red-300" title="Unbind from this finding (the snapshot is kept)" onClick={() => setConfirm(item.id)}>
                  <Link2Off className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
            <p className="mt-1 text-[11px] text-slate-500">
              {item.source === "operator" ? "attached by the operator" : `by ${item.agent || item.source}`} · {new Date(item.created_at).toLocaleString()} · SHA-256{" "}
              <span className="font-mono">{item.sha256.slice(0, 12)}</span>
            </p>
            {item.note && <p className="mt-1 text-sm text-slate-300">{item.note}</p>}
            {item.missing ? (
              <p className="mt-2 text-xs text-red-300">The snapshot is missing from the evidence store.</p>
            ) : (
              <details className="mt-2">
                <summary className="cursor-pointer text-xs text-bolt hover:underline">Request and response</summary>
                {(["request", "response"] as const).map((part) => (
                  <div key={part} className="mt-2">
                    <p className="mb-1 text-[10px] font-semibold uppercase tracking-wide text-slate-500">{part}</p>
                    <pre className="max-h-[40vh] overflow-auto whitespace-pre-wrap break-all rounded border border-line bg-ink p-2 font-mono text-xs text-slate-200">
                      {item[part] || "(empty)"}
                    </pre>
                  </div>
                ))}
              </details>
            )}
          </li>
        ))}
      </ol>
      {missing.length > 0 && (
        <div className="mt-2 rounded-lg border border-amber-500/30 bg-amber-500/5 p-2 text-xs text-amber-200">
          <b>Evidence gaps:</b> {missing.join(" ")}
        </div>
      )}
    </section>
  );
}

/** Traffic tab: bind the open request to one of the target's findings. */
export function AttachToFinding({ runId, requestId, targetId }: { runId: string; requestId: string; targetId: string }) {
  const [findings, setFindings] = useState<Finding[] | null>(null);
  const [fkey, setFkey] = useState("");
  const [role, setRole] = useState<EvidenceRole>("proof");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [done, setDone] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api
      .targetRegister(targetId)
      .then((r) => setFindings(r.findings.filter((f) => f.fkey)))
      .catch((e) => setError(e instanceof ApiError ? e.message : String(e)));
  }, [targetId]);

  const attach = () => {
    setBusy(true);
    setError(null);
    setDone(null);
    api
      .attachTraffic(runId, requestId, { fkey, role, note })
      .then((r) => setDone(r.attached ? "Attached." : "Already attached with this role."))
      .catch((e) => setError(e instanceof ApiError ? e.message : String(e)))
      .finally(() => setBusy(false));
  };

  return (
    <section className="mt-6 rounded-lg border border-line bg-panel p-3">
      <h3 className="mb-2 flex items-center gap-1.5 senko-eyebrow text-bolt">
        <Paperclip className="h-3.5 w-3.5" /> Attach to finding
      </h3>
      {findings && findings.length === 0 && <EmptyState compact icon={FileCheck2} title="No findings yet">Evidence attaches to findings once a run reports them.</EmptyState>}
      {findings && findings.length > 0 && (
        <div className="grid gap-2 sm:grid-cols-[1fr_auto]">
          <select className={inputClass} value={fkey} onChange={(e) => setFkey(e.target.value)}>
            <option value="">Choose a finding…</option>
            {findings.map((f) => (
              <option key={f.fkey} value={f.fkey}>
                [{f.severity}] {f.title}
              </option>
            ))}
          </select>
          <select className={inputClass} value={role} onChange={(e) => setRole(e.target.value as EvidenceRole)}>
            {(Object.keys(ROLE_LABELS) as EvidenceRole[]).map((r) => (
              <option key={r} value={r}>
                {ROLE_LABELS[r]}
              </option>
            ))}
          </select>
          <input className={cx(inputClass, "sm:col-span-2")} placeholder="One line: what this request shows (optional)" value={note} maxLength={500} onChange={(e) => setNote(e.target.value)} />
          <div className="flex items-center gap-3 sm:col-span-2">
            <Button onClick={attach} disabled={!fkey || busy}>
              Attach
            </Button>
            {done && <span className="text-xs text-emerald-300">{done}</span>}
          </div>
        </div>
      )}
      <ErrorBox message={error} />
    </section>
  );
}
