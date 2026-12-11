import { useEffect, useState } from "react";
import { Bell, BookOpen, Building2, Settings, Zap } from "lucide-react";
import { api, type Meta } from "./api";
import LlmSettingsPage from "./LlmSettingsPage";
import NewTargetPage from "./NewTargetPage";
import NotificationsPage from "./NotificationsPage";
import OperatorRequests from "./OperatorRequests";
import SkillsPage from "./SkillsPage";
import TargetPage, { type Tab as TargetTab } from "./TargetPage";
import TenantPage, { type TenantTab } from "./TenantPage";
import TenantsPage from "./TenantsPage";
import { cx } from "./ui";

type Route =
  | { page: "tenants" }
  | { page: "tenant"; id: string; tab: TenantTab }
  | { page: "new-target"; tenantId: string }
  | { page: "target"; id: string; autoStart?: boolean; tab?: TargetTab }
  | { page: "settings" }
  | { page: "notifications" }
  | { page: "skills" };

// Tabs a link can open (Discord alerts link to findings / runs).
const TARGET_TABS: TargetTab[] = ["findings", "assets", "coverage", "board", "flow", "live", "thunderline", "runs"];

function parseHash(): Route {
  const [page, id, sub] = window.location.hash.replace(/^#\/?/, "").split("/");
  if (page === "settings") return { page: "settings" };
  if (page === "skills") return { page: "skills" };
  if (page === "notifications") return { page: "notifications" };
  if (page === "tenant" && id) {
    if (sub === "new-target") return { page: "new-target", tenantId: id };
    return { page: "tenant", id, tab: sub === "targets" ? "targets" : "dashboard" };
  }
  if (page === "target" && id) return { page: "target", id, tab: TARGET_TABS.find((t) => t === sub) };
  return { page: "tenants" };
}

function toHash(route: Route): string {
  switch (route.page) {
    case "tenant":
      return `#/tenant/${route.id}/${route.tab}`;
    case "new-target":
      return `#/tenant/${route.tenantId}/new-target`;
    case "target":
      return `#/target/${route.id}${route.tab ? `/${route.tab}` : ""}`;
    default:
      return `#/${route.page}`;
  }
}

export default function App() {
  const [route, setRoute] = useState<Route>(parseHash);
  const [meta, setMeta] = useState<Meta | null>(null);

  useEffect(() => {
    api.meta().then(setMeta).catch(() => undefined);
    const onHash = () => setRoute(parseHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const go = (next: Route) => {
    setRoute(next);
    const hash = toHash(next);
    if (window.location.hash !== hash) window.history.pushState(null, "", hash);
    window.scrollTo(0, 0);
  };

  const nav = [
    {
      id: "tenants",
      label: "Tenants",
      icon: Building2,
      active: !["settings", "skills", "notifications"].includes(route.page),
    },
    { id: "skills", label: "Skills", icon: BookOpen, active: route.page === "skills" },
    { id: "notifications", label: "Notifications", icon: Bell, active: route.page === "notifications" },
    { id: "settings", label: "LLM Settings", icon: Settings, active: route.page === "settings" },
  ] as const;

  return (
    <div className="flex min-h-full">
      <aside className="hidden w-60 shrink-0 border-r border-line bg-black/60 p-4 md:block">
        <div className="mb-8 flex items-center gap-2 px-2">
          <Zap className="h-5 w-5 text-bolt drop-shadow-[0_0_8px_rgba(31,182,255,0.8)]" />
          <span className="text-lg font-semibold tracking-tight text-white">Senko</span>
        </div>
        <nav className="space-y-1">
          {nav.map((item) => (
            <button
              key={item.id}
              onClick={() => go({ page: item.id })}
              className={cx(
                "flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm transition-colors",
                item.active ? "bg-bolt/10 text-bolt-bright" : "text-slate-400 hover:bg-white/5 hover:text-white"
              )}
            >
              <item.icon className="h-4 w-4" />
              {item.label}
            </button>
          ))}
        </nav>
        <p className="mt-10 px-2 text-[11px] leading-relaxed text-slate-600">
          Senko · Modified by Kaolat
          <br />
          Based on Strix (Apache-2.0)
        </p>
      </aside>

      <main className="min-w-0 flex-1">
        <div className="flex items-center gap-2 border-b border-line px-4 py-3 md:hidden">
          <Zap className="h-5 w-5 text-bolt" />
          <span className="font-semibold">Senko</span>
          <div className="ml-auto flex gap-3 text-sm">
            <button onClick={() => go({ page: "tenants" })}>Tenants</button>
            <button onClick={() => go({ page: "skills" })}>Skills</button>
            <button onClick={() => go({ page: "settings" })}>Settings</button>
          </div>
        </div>
        <div className="mx-auto max-w-6xl px-4 py-8 sm:px-8">
          {route.page === "tenants" && <TenantsPage onOpen={(id) => go({ page: "tenant", id, tab: "dashboard" })} />}
          {route.page === "tenant" && (
            <TenantPage
              key={route.id}
              tenantId={route.id}
              tab={route.tab}
              onTab={(tab) => go({ page: "tenant", id: route.id, tab })}
              onBack={() => go({ page: "tenants" })}
              onOpenTarget={(id) => go({ page: "target", id })}
              onNewTarget={() => go({ page: "new-target", tenantId: route.id })}
            />
          )}
          {route.page === "new-target" && (
            <NewTargetPage
              meta={meta}
              tenantId={route.tenantId}
              onBack={() => go({ page: "tenant", id: route.tenantId, tab: "targets" })}
              onOpenSettings={() => go({ page: "settings" })}
              onCreated={(id, startNow) => go({ page: "target", id, autoStart: startNow })}
            />
          )}
          {route.page === "target" && (
            <TargetPage
              meta={meta}
              key={route.id + (route.tab ?? "")}
              targetId={route.id}
              autoStart={route.autoStart === true}
              initialTab={route.tab}
              onBack={(tenantId) => go(tenantId ? { page: "tenant", id: tenantId, tab: "targets" } : { page: "tenants" })}
            />
          )}
          {route.page === "settings" && <LlmSettingsPage meta={meta} />}
          {route.page === "skills" && <SkillsPage />}
          {route.page === "notifications" && <NotificationsPage />}
        </div>
      </main>
      <OperatorRequests onOpenTarget={(id) => go({ page: "target", id, tab: "thunderline" })} />
    </div>
  );
}
