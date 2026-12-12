import { useCallback, useEffect, useState } from "react";
import { Download, FileText, LayoutDashboard, Plus, Target as TargetIcon, Trash2 } from "lucide-react";
import { api, SEVERITIES, type Dashboard, type Target, type Tenant } from "./api";
import { Legend, SEV_COLOR, SeverityBadge, SeverityBars, SeverityChips, StackedRows, StatTile, Timeline } from "./charts";
import { Button, Card, ErrorBox, PageHeader, StatusPill, TabBar, cx, inputClass, segGroup, segItem, Skeleton } from "./ui";

export type TenantTab = "dashboard" | "targets";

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
      <PageHeader
        rail={false}
        back={{ label: "All tenants", onClick: onBack }}
        title={tenant?.name ?? "…"}
        meta={tenant?.contact || undefined}
        actions={
          <>
            <div className={segGroup} role="group" aria-label="Export">
              <a className={segItem} href={api.tenantReportUrl(tenantId, "html", false)} target="_blank" rel="noreferrer" title="Report of every target of this client">
                <FileText className="h-4 w-4" /> Report
              </a>
              <a className={segItem} href={api.tenantReportUrl(tenantId, "html")} download title="Download the report as HTML">
                <Download className="h-4 w-4" /> HTML
              </a>
              <a className={segItem} href={api.tenantReportUrl(tenantId, "md")} download title="Download the report as Markdown">
                Markdown
              </a>
              <a className={segItem} href={api.tenantCsvUrl(tenantId)} download title="Every finding of every target, with its status">
                CSV
              </a>
            </div>
            <Button kind="danger" onClick={remove} disabled={!tenant || tenant.active_runs > 0}>
              <Trash2 className="h-4 w-4" /> Delete tenant
            </Button>
            <Button onClick={onNewTarget}>
              <Plus className="h-4 w-4" /> Add target
            </Button>
          </>
        }
      />
      <ErrorBox message={error} />

      <TabBar
        active={tab}
        onPick={onTab}
        tabs={tabs.map((t) => ({
          id: t.id,
          label: t.label,
          icon: t.icon,
          extra: t.id === "targets" && tenant && <span className="text-xs text-slate-500">{tenant.target_count}</span>,
        }))}
      />

      <div key={tab} className="senko-tab">
        {tab === "dashboard" ? (
          <DashboardTab tenantId={tenantId} onOpenTarget={onOpenTarget} onNewTarget={onNewTarget} />
        ) : (
          <TargetsTab tenantId={tenantId} onOpenTarget={onOpenTarget} />
        )}
      </div>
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

  if (!dash)
    return error ? (
      <ErrorBox message={error} />
    ) : (
      <div className="space-y-4" role="status" aria-label="Loading">
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          {[0, 1, 2, 3].map((i) => (
            <Skeleton key={i} className="h-[104px] rounded-xl" />
          ))}
        </div>
        <Skeleton className="h-56 w-full rounded-xl" />
      </div>
    );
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

      <div className="grid gap-4 lg:grid-cols-5 3xl:grid-cols-12">
        <Card className="lg:col-span-2 3xl:col-span-3">
          <h3 className="mb-4 text-sm font-semibold text-white">Open findings by severity</h3>
          <SeverityBars counts={dash.severity} />
        </Card>
        <Card className="lg:col-span-3 3xl:col-span-4">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-white">Riskiest targets</h3>
            <Legend />
          </div>
          <StackedRows rows={dash.targets_by_risk} onOpen={onOpenTarget} />
        </Card>

      <Card className="lg:col-span-5 3xl:col-span-5">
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
      </div>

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
          className={inputClass + " max-w-sm"}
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
            className="group grid w-full grid-cols-[1fr_auto] items-center gap-4 border-b border-line bg-panel px-5 py-3.5 text-left last:border-b-0 hover:bg-raise md:grid-cols-[minmax(0,2fr)_160px_200px_minmax(0,1fr)]"
          >
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <span
                  className="h-2 w-2 shrink-0 rounded-full"
                  style={{ background: worst(t) >= 0 ? SEV_COLOR[SEVERITIES[worst(t)]] : "#1a2230" }}
                />
                <span className="truncate font-display text-[15px] font-semibold text-white group-hover:text-bolt-bright">{t.name}</span>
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
                <span className="inline-flex items-center gap-2 text-xs text-bolt-bright">
                  <span className="senko-live" /> running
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
