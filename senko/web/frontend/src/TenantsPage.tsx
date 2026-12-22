import { useEffect, useState } from "react";
import { Building2, Plus } from "lucide-react";
import { api, ApiError, type Problem, type Tenant } from "./api";
import { SeverityChips, SeverityStrip } from "./charts";
import { Button, Card, EmptyState, ErrorBox, Field, PageHeader, Skeleton, inputClass } from "./ui";

export default function TenantsPage({ onOpen }: { onOpen: (id: string) => void }) {
  const [tenants, setTenants] = useState<Tenant[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState("");
  const [contact, setContact] = useState("");
  const [problems, setProblems] = useState<Problem[]>([]);

  const load = () => api.tenants().then(setTenants).catch((e) => setError(String(e.message ?? e)));
  useEffect(() => {
    void load();
  }, []);

  const create = async () => {
    setProblems([]);
    setError(null);
    try {
      const t = await api.createTenant({ name: name.trim(), contact: contact.trim() || null });
      onOpen(t.id);
    } catch (e) {
      if (e instanceof ApiError) {
        setProblems(e.problems);
        setError(e.message);
      } else setError(String(e));
    }
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title="Tenants"
        meta="Each client gets its own targets, findings and dashboard."
        actions={
          <Button onClick={() => setAdding((v) => !v)}>
            <Plus className="h-4 w-4" /> New tenant
          </Button>
        }
      />

      {adding && (
        <Card className="space-y-4">
          <div className="grid gap-4 md:grid-cols-2">
            <Field label="Client name" problems={problems} name="name">
              <input autoFocus className={inputClass} value={name} onChange={(e) => setName(e.target.value)} placeholder="Kaolat Inc" />
            </Field>
            <Field label="Contact" hint="Optional. Who to send the report to." problems={problems} name="contact">
              <input className={inputClass} value={contact} onChange={(e) => setContact(e.target.value)} />
            </Field>
          </div>
          <div className="flex gap-2">
            <Button onClick={create} disabled={!name.trim()}>
              Create tenant
            </Button>
            <Button kind="ghost" onClick={() => setAdding(false)}>
              Cancel
            </Button>
          </div>
        </Card>
      )}

      <ErrorBox message={error} />
      {tenants && tenants.length === 0 && !adding && (
        <EmptyState
          icon={Building2}
          title="No tenants yet"
          action={
            <Button onClick={() => setAdding(true)}>
              <Plus className="h-4 w-4" /> Add your first client
            </Button>
          }
        >
          A tenant is one client. Its targets, runs and findings live inside it.
        </EmptyState>
      )}

      {!tenants && !error && (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3 3xl:grid-cols-4" role="status" aria-label="Loading">
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-[178px] rounded-xl" />
          ))}
        </div>
      )}
      <div className="senko-stagger grid gap-4 md:grid-cols-2 xl:grid-cols-3 3xl:grid-cols-4">
        {tenants?.map((t) => (
          <button
            key={t.id}
            onClick={() => onOpen(t.id)}
            className="group flex flex-col rounded-xl border border-line bg-panel p-5 text-left transition-colors hover:border-bolt/60 hover:bg-raise"
          >
            <div className="flex items-start gap-3">
              <span className="grid h-10 w-10 shrink-0 place-items-center rounded-lg border border-line-strong bg-ink text-bolt group-hover:border-bolt/50">
                <Building2 className="h-[18px] w-[18px]" />
              </span>
              <div className="min-w-0 flex-1">
                <p className="truncate font-display text-[17px] font-semibold text-white group-hover:text-bolt-bright">{t.name}</p>
                <p className="truncate text-xs text-slate-500">
                  {t.contact || "No contact"}
                  {t.last_activity && <> · active {new Date(t.last_activity).toLocaleDateString()}</>}
                </p>
              </div>
              {t.active_runs > 0 && t.active_runs === t.paused_runs && (
                <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-violet-500/40 bg-violet-500/10 px-2 py-0.5 text-xs text-violet-300">
                  {t.paused_runs} paused
                </span>
              )}
              {t.active_runs > t.paused_runs && (
                <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-bolt/40 bg-bolt/10 px-2 py-0.5 text-xs text-bolt-bright">
                  <span className="senko-live" /> {t.active_runs - t.paused_runs} running
                </span>
              )}
            </div>
            <dl className="mt-5 grid grid-cols-3 gap-3">
              {(
                [
                  ["Targets", t.target_count],
                  ["Runs", t.run_count],
                  ["Open findings", t.finding_count],
                ] as const
              ).map(([label, n]) => (
                <div key={label}>
                  <dt className="text-[11px] text-slate-500">{label}</dt>
                  <dd className="font-display text-xl font-semibold text-slate-100">{n}</dd>
                </div>
              ))}
            </dl>
            <SeverityStrip counts={t.severity} className="mt-4" />
            <div className="mt-2 flex min-h-5 items-center">
              <SeverityChips counts={t.severity} />
            </div>
          </button>
        ))}
      </div>
    </div>
  );
}
