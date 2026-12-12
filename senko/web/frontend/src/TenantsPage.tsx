import { useEffect, useState } from "react";
import { Building2, Plus, Radio } from "lucide-react";
import { api, ApiError, type Problem, type Tenant } from "./api";
import { SeverityChips } from "./charts";
import { Button, Card, ErrorBox, Field, inputClass } from "./ui";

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
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold text-white">Tenants</h1>
          <p className="mt-1 text-sm text-slate-400">Each client gets its own targets, findings and dashboard.</p>
        </div>
        <Button onClick={() => setAdding((v) => !v)}>
          <Plus className="h-4 w-4" /> New tenant
        </Button>
      </div>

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
        <Card className="text-center text-sm text-slate-400">No tenants yet. Add your first client.</Card>
      )}

      <div className="senko-stagger grid gap-3 md:grid-cols-2">
        {tenants?.map((t) => (
          <button
            key={t.id}
            onClick={() => onOpen(t.id)}
            className="group rounded-xl border border-line bg-panel p-5 text-left transition-colors hover:border-bolt/60"
          >
            <div className="flex items-center gap-3">
              <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-bolt/10 text-bolt">
                <Building2 className="h-4.5 w-4.5" />
              </span>
              <div className="min-w-0 flex-1">
                <p className="truncate font-medium text-white group-hover:text-bolt-bright">{t.name}</p>
                <p className="truncate text-xs text-slate-500">
                  {t.target_count} targets · {t.run_count} runs
                  {t.last_activity && ` · last ${new Date(t.last_activity).toLocaleDateString()}`}
                </p>
              </div>
              {t.active_runs > 0 && (
                <span className="inline-flex shrink-0 items-center gap-1 rounded-full border border-bolt/40 bg-bolt/10 px-2 py-0.5 text-xs text-bolt-bright">
                  <Radio className="h-3 w-3" /> {t.active_runs} running
                </span>
              )}
            </div>
            <div className="mt-4 flex items-center justify-between border-t border-line pt-3">
              <span className="text-xs text-slate-500">{t.finding_count} open findings</span>
              <SeverityChips counts={t.severity} />
            </div>
          </button>
        ))}
      </div>
    </div>
  );
}
