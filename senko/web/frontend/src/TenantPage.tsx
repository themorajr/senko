import { useCallback, useEffect, useState } from "react";
import { Download, FileText, LayoutDashboard, Plus, Target as TargetIcon, Trash2 } from "lucide-react";
import { api, SEVERITIES, type Dashboard, type Target, type Tenant } from "./api";
import { Legend, SEV_COLOR, SeverityBadge, SeverityBars, SeverityChips, SeverityHeatmap, StatTile, Timeline, TrendArea } from "./charts";
import { Button, Card, EmptyState, ErrorBox, PageHeader, StatusPill, TabBar, cx, inputClass, plural, segGroup, segItem, Skeleton } from "./ui";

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
  const [loadError, setLoadError] = useState<string | null>(null); // clears itself when the next poll works

  useEffect(() => {
    const load = () =>
      api
        .tenant(tenantId)
        .then((t) => {
          setTenant(t);
          setLoadError(null);
        })
        .catch((e) => setLoadError(String(e.message ?? e)));
    void load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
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
  const [trend, setTrend] = useState<"total" | "daily">("total");
  const [heat, setHeat] = useState<Target[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api
      .dashboard(tenantId, days)
      .then((d) => {
        setDash(d);
        setError(null);
      })
      .catch((e) => setError(String(e.message ?? e)));
    api.targets(tenantId).then(setHeat).catch(() => undefined);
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
      <EmptyState
        icon={TargetIcon}
        title="No targets for this client yet"
        action={
          <Button onClick={onNewTarget}>
            <Plus className="h-4 w-4" /> Add the first target
          </Button>
        }
      >
        Add a website, API or code folder. The dashboard fills in after its first run.
      </EmptyState>
    );
  }
  const working = t.active_runs - t.paused_runs;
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
          sub={
            t.active_runs
              ? [working && `${working} running now`, t.paused_runs && `${t.paused_runs} paused`].filter(Boolean).join(", ")
              : `${dash.run_status.completed ?? 0} completed`
          }
        />
      </div>

      <div className="grid gap-4 lg:grid-cols-5 3xl:grid-cols-12">
        <Card className="lg:col-span-2 3xl:col-span-3">
          <h3 className="mb-4 text-sm font-semibold text-white">Open findings by severity</h3>
          <SeverityBars counts={dash.severity} />
        </Card>
        <Card className="lg:col-span-3 3xl:col-span-4">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-white">Severity heatmap</h3>
              <p className="text-xs text-slate-500">Open findings per target, latest run. Darker = more.</p>
            </div>
          </div>
          <SeverityHeatmap
            rows={(heat ?? []).map((x) => ({ id: x.id, name: x.name, severity: x.severity, active: x.active && !x.paused }))}
            onOpen={onOpenTarget}
          />
        </Card>

        <Card className="lg:col-span-5 3xl:col-span-5">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 className="text-sm font-semibold text-white">Vulnerability trend</h3>
              <p className="text-xs text-slate-500">
                {trend === "total" ? "Running total of findings reported, by severity" : "Findings reported per day"}
              </p>
            </div>
            <div className="flex flex-wrap gap-2">
              <div className="flex rounded-lg border border-line p-0.5 text-xs" role="group" aria-label="Trend view">
                {(
                  [
                    ["total", "Running total"],
                    ["daily", "Per day"],
                  ] as const
                ).map(([k, label]) => (
                  <button
                    key={k}
                    onClick={() => setTrend(k)}
                    aria-pressed={trend === k}
                    className={cx("rounded-md px-2.5 py-1", trend === k ? "bg-bolt/15 text-bolt-bright" : "text-slate-400 hover:text-white")}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <div className="flex rounded-lg border border-line p-0.5 text-xs" role="group" aria-label="Time range">
                {[7, 30, 90].map((d) => (
                  <button
                    key={d}
                    onClick={() => setDays(d)}
                    aria-pressed={days === d}
                    className={cx("rounded-md px-2.5 py-1", days === d ? "bg-bolt/15 text-bolt-bright" : "text-slate-400 hover:text-white")}
                  >
                    {d}d
                  </button>
                ))}
              </div>
            </div>
          </div>
          {trend === "total" ? <TrendArea days={dash.timeline} height={220} /> : <Timeline days={dash.timeline} />}
          <div className="mt-3">
            <Legend />
          </div>
        </Card>
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <h3 className="mb-3 text-sm font-semibold text-white">Latest findings</h3>
          {!dash.recent_findings.length && <EmptyState compact title="Nothing reported yet">Findings show up here as agents report them.</EmptyState>}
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
          {!dash.recent_runs.length && <EmptyState compact title="No runs yet">Start a run from any target.</EmptyState>}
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
    const load = () =>
      api
        .targets(tenantId)
        .then((ts) => {
          setTargets(ts);
          setError(null);
        })
        .catch((e) => setError(String(e.message ?? e)));
    void load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, [tenantId]);

  const words = query.trim().toLowerCase();
  const shown = (targets ?? []).filter((t) => [t.name, ...t.scope, t.source_dir ?? ""].some((s) => s.toLowerCase().includes(words)));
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
        {targets && (
          <span className="ml-auto text-xs text-slate-500">
            {words ? `${shown.length} of ${plural(targets.length, "target")}` : plural(targets.length, "target")}
          </span>
        )}
      </div>
      {targets && targets.length === 0 && <EmptyState icon={TargetIcon} title="No targets yet">Use Add target to add the first one.</EmptyState>}
      {!targets && !error && <Skeleton className="h-40 w-full rounded-xl" />}
      {!!targets?.length && !shown.length && <EmptyState compact title="No target matches">Try another name or host.</EmptyState>}
      <div className={cx("overflow-hidden rounded-xl border border-line", !shown.length && "hidden")}>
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
              {t.paused ? (
                <span className="inline-flex items-center gap-2 text-xs text-violet-300">
                  <span className="h-1.5 w-1.5 rounded-full bg-violet-400" /> paused
                </span>
              ) : t.active ? (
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
