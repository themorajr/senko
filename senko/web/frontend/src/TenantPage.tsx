import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, Download, FileText, LayoutDashboard, Plus, Radio, Target as TargetIcon, Trash2 } from "lucide-react";
import { api, SEVERITIES, type Dashboard, type Target, type Tenant } from "./api";
import { Legend, SEV_COLOR, SeverityBadge, SeverityBars, SeverityChips, StackedRows, StatTile, Timeline } from "./charts";
import { Button, Card, ErrorBox, StatusPill, cx } from "./ui";

export type TenantTab = "dashboard" | "targets";

const linkButton =
  "inline-flex items-center gap-1.5 rounded-lg border border-line px-3.5 py-2 text-sm font-semibold text-slate-200 transition-colors hover:border-bolt hover:text-bolt-bright";

export default function TenantPage({
  tenantId,
  tab,
  onTab,
  onBack,
  onOpenTarget,
  onNewTarget,
}: {
  tenantId: string;
  tab: TenantTab;
  onTab: (tab: TenantTab) => void;
  onBack: () => void;
  onOpenTarget: (id: string) => void;
  onNewTarget: () => void;
}) {
  const [tenant, setTenant] = useState<Tenant | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.tenant(tenantId).then(setTenant).catch((e) => setError(String(e.message ?? e)));
  }, [tenantId]);

  const remove = async () => {
    if (!tenant) return;
    const typed = window.prompt(`Delete ${tenant.name} with all its targets and findings? Type the name to confirm.`);
    if (typed !== tenant.name) return;
    try {
      await api.deleteTenant(tenant.id);
      onBack();
    } catch (e) {
      setError(String((e as Error).message ?? e));
    }
  };

  const tabs = [
    { id: "dashboard", label: "Dashboard", icon: LayoutDashboard },
    { id: "targets", label: "Targets", icon: TargetIcon },
  ] as const;

  return (
    <div className="space-y-6">
      <button onClick={onBack} className="inline-flex items-center gap-1 text-sm text-slate-400 hover:text-white">
        <ArrowLeft className="h-4 w-4" /> Tenants
      </button>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold text-white">{tenant?.name ?? "…"}</h1>
          {tenant?.contact && <p className="mt-1 text-sm text-slate-400">{tenant.contact}</p>}
        </div>
        <div className="flex flex-wrap gap-2">
          <a className={linkButton} href={api.tenantReportUrl(tenantId, "html", false)} target="_blank" rel="noreferrer" title="Report of every target of this client">
            <FileText className="h-4 w-4" /> Report
          </a>
          <a className={linkButton} href={api.tenantReportUrl(tenantId, "html")} download>
            <Download className="h-4 w-4" /> HTML
          </a>
          <a className={linkButton} href={api.tenantReportUrl(tenantId, "md")} download>
            <Download className="h-4 w-4" /> Markdown
          </a>
          <a className={linkButton} href={api.tenantCsvUrl(tenantId)} download title="Every finding of every target, with its status">
            <Download className="h-4 w-4" /> CSV
          </a>
          <Button kind="danger" onClick={remove} disabled={!tenant || tenant.active_runs > 0}>
            <Trash2 className="h-4 w-4" /> Delete tenant
          </Button>
          <Button onClick={onNewTarget}>
            <Plus className="h-4 w-4" /> Add target
          </Button>
        </div>
      </div>
      <ErrorBox message={error} />

      <div className="flex gap-1 border-b border-line">
        {tabs.map((t) => (
          <button
            key={t.id}
            onClick={() => onTab(t.id)}
            className={cx(
              "-mb-px inline-flex items-center gap-1.5 border-b-2 px-4 py-2 text-sm",
              tab === t.id ? "border-bolt text-bolt-bright" : "border-transparent text-slate-400 hover:text-white"
            )}
          >
            <t.icon className="h-4 w-4" /> {t.label}
            {t.id === "targets" && tenant && <span className="text-xs text-slate-500">{tenant.target_count}</span>}
          </button>
        ))}
      </div>

      {tab === "dashboard" ? (
        <DashboardTab tenantId={tenantId} onOpenTarget={onOpenTarget} onNewTarget={onNewTarget} />
      ) : (
        <TargetsTab tenantId={tenantId} onOpenTarget={onOpenTarget} />
      )}
    </div>
  );
}

function DashboardTab({
  tenantId,
  onOpenTarget,
  onNewTarget,
}: {
  tenantId: string;
  onOpenTarget: (id: string) => void;
  onNewTarget: () => void;
}) {
  const [dash, setDash] = useState<Dashboard | null>(null);
  const [days, setDays] = useState(30);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api.dashboard(tenantId, days).then(setDash).catch((e) => setError(String(e.message ?? e)));
  }, [tenantId, days]);

  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [load]);

  if (!dash) return <ErrorBox message={error} />;
  const t = dash.tenant;
  if (t.target_count === 0) {
    return (
      <Card className="space-y-3 text-center">
        <p className="text-sm text-slate-400">No targets for this tenant yet.</p>
        <div>
          <Button onClick={onNewTarget}>
            <Plus className="h-4 w-4" /> Add the first target
          </Button>
        </div>
      </Card>
    );
  }
  const severe = dash.severity.critical + dash.severity.high;

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatTile label="Targets" value={t.target_count} sub={dash.never_scanned ? `${dash.never_scanned} never scanned` : "all scanned"} />
        <StatTile label="Open findings" value={t.finding_count} sub="latest run of each target" />
        <StatTile label="Critical + High" value={severe} accent={severe > 0} sub={severe ? "fix these first" : "none open"} />
        <StatTile
          label="Runs"
          value={t.run_count}
          sub={t.active_runs ? `${t.active_runs} running now` : `${dash.run_status.completed ?? 0} completed`}
        />
      </div>

      <div className="grid gap-4 lg:grid-cols-5">
        <Card className="lg:col-span-2">
          <h3 className="mb-4 text-sm font-semibold text-white">Open findings by severity</h3>
          <SeverityBars counts={dash.severity} />
        </Card>
        <Card className="lg:col-span-3">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-white">Riskiest targets</h3>
            <Legend />
          </div>
          <StackedRows rows={dash.targets_by_risk} onOpen={onOpenTarget} />
        </Card>
      </div>

      <Card>
        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-semibold text-white">Findings reported per day</h3>
          <div className="flex rounded-lg border border-line p-0.5 text-xs">
            {[7, 30, 90].map((d) => (
              <button
                key={d}
                onClick={() => setDays(d)}
                className={cx("rounded-md px-2.5 py-1", days === d ? "bg-bolt/15 text-bolt-bright" : "text-slate-400 hover:text-white")}
              >
                {d} days
              </button>
            ))}
          </div>
        </div>
        <Timeline days={dash.timeline} />
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <h3 className="mb-3 text-sm font-semibold text-white">Latest findings</h3>
          {!dash.recent_findings.length && <p className="text-sm text-slate-500">Nothing reported yet.</p>}
          <ul className="divide-y divide-line">
            {dash.recent_findings.map((f) => (
              <li key={`${f.run_id}-${f.id}`}>
                <button onClick={() => f.target_id && onOpenTarget(f.target_id)} className="flex w-full items-center gap-3 py-2 text-left hover:text-white">
                  <SeverityBadge severity={f.severity} />
                  <span className="min-w-0 flex-1 truncate text-sm text-slate-200">{f.title}</span>
                  <span className="max-w-[35%] truncate text-xs text-slate-500">{f.target_name}</span>
                </button>
              </li>
            ))}
          </ul>
        </Card>
        <Card>
          <h3 className="mb-3 text-sm font-semibold text-white">Recent runs</h3>
          {!dash.recent_runs.length && <p className="text-sm text-slate-500">No runs yet.</p>}
          <ul className="divide-y divide-line">
            {dash.recent_runs.map((r) => (
              <li key={r.id}>
                <button onClick={() => r.target_id && onOpenTarget(r.target_id)} className="flex w-full items-center gap-3 py-2 text-left">
                  <StatusPill status={r.status} />
                  <span className="min-w-0 flex-1 truncate text-sm text-slate-200">{r.target_name}</span>
                  <span className="text-xs text-slate-500">{r.finding_count} findings</span>
                  <span className="text-xs text-slate-500">{new Date(r.created_at).toLocaleDateString()}</span>
                </button>
              </li>
            ))}
          </ul>
        </Card>
      </div>
    </div>
  );
}

function TargetsTab({ tenantId, onOpenTarget }: { tenantId: string; onOpenTarget: (id: string) => void }) {
  const [targets, setTargets] = useState<Target[] | null>(null);
  const [query, setQuery] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const load = () => api.targets(tenantId).then(setTargets).catch((e) => setError(String(e.message ?? e)));
    void load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [tenantId]);

  const shown = (targets ?? []).filter(
    (t) => !query || t.name.toLowerCase().includes(query.toLowerCase()) || t.scope.some((s) => s.includes(query))
  );
  const worst = (t: Target) => SEVERITIES.findIndex((s) => t.severity[s] > 0);

  return (
    <div className="space-y-3">
      <ErrorBox message={error} />
      <div className="flex flex-wrap items-center gap-2">
        <input
          className="w-full max-w-xs rounded-lg border border-line bg-ink px-3 py-2 text-sm text-slate-100 placeholder:text-slate-600 focus:border-bolt focus:outline-none"
          placeholder="Search targets"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
        <span className="ml-auto text-xs text-slate-500">
          {shown.length} of {targets?.length ?? 0} targets
        </span>
      </div>
      {targets && targets.length === 0 && <Card className="text-center text-sm text-slate-400">No targets yet.</Card>}
      <div className="overflow-hidden rounded-xl border border-line">
        {shown.map((t) => (
          <button
            key={t.id}
            onClick={() => onOpenTarget(t.id)}
            className="grid w-full grid-cols-[1fr_auto] items-center gap-3 border-b border-line bg-panel px-4 py-3 text-left last:border-b-0 hover:bg-white/[0.03] md:grid-cols-[minmax(0,1.4fr)_120px_150px_minmax(0,1fr)]"
          >
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <span
                  className="h-2 w-2 shrink-0 rounded-full"
                  style={{ background: worst(t) >= 0 ? SEV_COLOR[SEVERITIES[worst(t)]] : "#1a2230" }}
                />
                <span className="truncate font-medium text-white">{t.name}</span>
                {t.bulk && <span className="rounded border border-amber-500/30 px-1.5 text-[10px] uppercase text-amber-300">bulk</span>}
              </div>
              <p className="mt-0.5 truncate font-mono text-xs text-slate-500">{t.scope.length ? t.scope.join(" · ") : `source: ${t.source_dir}`}</p>
            </div>
            <span className="hidden text-xs text-slate-400 md:block">
              {t.run_level} · {t.guard_template}
              {t.whitebox && " · whitebox"}
            </span>
            <span className="hidden md:block">
              {t.active ? (
                <span className="inline-flex items-center gap-1 text-xs text-bolt-bright">
                  <Radio className="h-3 w-3" /> running
                </span>
              ) : t.last_run ? (
                <span className="text-xs text-slate-400">
                  {t.last_run.status} · {new Date(t.last_run.created_at).toLocaleDateString()}
                </span>
              ) : (
                <span className="text-xs text-slate-600">never scanned</span>
              )}
            </span>
            <span className="justify-self-end">
              <SeverityChips counts={t.severity} />
            </span>
          </button>
        ))}
      </div>
    </div>
  );
}
