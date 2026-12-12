import { useEffect, useState } from "react";
import { Bell, BookOpen, Building2, LogOut, Settings, Shield, ShieldAlert, ShieldCheck, Zap } from "lucide-react";
import { api, LOGIN_EVENT, type AuthStatus, type Meta } from "./api";
import SecurityPage, { LoginPage } from "./SecurityPage";
import GuardTemplatesPage from "./GuardTemplatesPage";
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
  | { page: "security" }
  | { page: "guards" }
  | { page: "skills" };

// Tabs a link can open (Discord alerts link to findings / runs).
const TARGET_TABS: TargetTab[] = ["findings", "assets", "coverage", "board", "flow", "live", "thunderline", "traffic", "tools", "runs"];

function parseHash(): Route {
  const [page, id, sub] = window.location.hash.replace(/^#\/?/, "").split("/");
  if (page === "settings") return { page: "settings" };
  if (page === "skills") return { page: "skills" };
  if (page === "guard-templates") return { page: "guards" };
  if (page === "notifications") return { page: "notifications" };
  if (page === "security") return { page: "security" };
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
    case "guards":
      return "#/guard-templates";
    default:
      return `#/${route.page}`;
  }
}

export default function App() {
  const [route, setRoute] = useState<Route>(parseHash);
  const [meta, setMeta] = useState<Meta | null>(null);
  const [auth, setAuth] = useState<AuthStatus | null>(null);
  const signedIn = !!auth && auth.authenticated;

  useEffect(() => {
    api
      .authStatus()
      .then(setAuth)
      .catch(() =>
        setAuth({ enabled: false, authenticated: true, env_managed: false, set_at: null, session_hours: 12, min_length: 10, setup_required: false, open_allowed: true }),
      );
    const onLogin = () =>
      api
        .authStatus()
        .then(setAuth)
        .catch(() => setAuth((a) => (a ? { ...a, authenticated: false } : a)));
    window.addEventListener(LOGIN_EVENT, onLogin);
    const onHash = () => setRoute(parseHash());
    window.addEventListener("hashchange", onHash);
    return () => {
      window.removeEventListener("hashchange", onHash);
      window.removeEventListener(LOGIN_EVENT, onLogin);
    };
  }, []);

  useEffect(() => {
    if (signedIn) api.meta().then(setMeta).catch(() => undefined);
  }, [signedIn]);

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
      active: !["settings", "skills", "notifications", "security", "guards"].includes(route.page),
    },
    { id: "skills", label: "Skills", icon: BookOpen, active: route.page === "skills" },
    { id: "guards", label: "Guard templates", icon: ShieldCheck, active: route.page === "guards" },
    { id: "notifications", label: "Notifications", icon: Bell, active: route.page === "notifications" },
    { id: "settings", label: "LLM Settings", icon: Settings, active: route.page === "settings" },
    { id: "security", label: "Security", icon: Shield, active: route.page === "security" },
  ] as const;

  if (!auth) return <div className="senko-backdrop min-h-full" />;
  if (!signedIn) return <LoginPage status={auth} onDone={setAuth} />;

  // A new page fades in; switching tabs inside a page animates only the tab panel.
  const pageKey = route.page === "tenant" || route.page === "target" ? `${route.page}:${route.id}` : route.page;

  return (
    <div className="flex min-h-full">
      <aside className="hidden w-60 shrink-0 border-r border-line bg-black/60 p-4 md:block">
        <div className="mb-8 flex items-center gap-2 px-2">
          <Zap className="bolt-glow h-5 w-5 text-bolt" />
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
        {auth.enabled && (
          <button
            onClick={() => api.logout().then(setAuth)}
            className="mt-4 flex w-full items-center gap-2 rounded-lg px-3 py-2 text-sm text-slate-500 hover:bg-white/5 hover:text-white"
          >
            <LogOut className="h-4 w-4" /> Sign out
          </button>
        )}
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
          <div className="ml-auto flex min-w-0 gap-3 overflow-x-auto whitespace-nowrap text-sm [scrollbar-width:none]">
            {nav.map((item) => (
              <button key={item.id} onClick={() => go({ page: item.id })} className={item.active ? "text-bolt-bright" : "text-slate-300"}>
                {item.id === "settings" ? "Settings" : item.label}
              </button>
            ))}
          </div>
        </div>
        {!auth.enabled && route.page !== "security" && (
          <button
            onClick={() => go({ page: "security" })}
            className="flex w-full items-center gap-2 border-b border-amber-500/30 bg-amber-500/10 px-4 py-2 text-left text-xs text-amber-200 hover:bg-amber-500/15 sm:px-8"
          >
            <ShieldAlert className="h-4 w-4 shrink-0" />
            No admin password: anyone who can reach this port can use Senko. Set one on the Security page.
          </button>
        )}
        <div key={pageKey} className="senko-page mx-auto max-w-6xl px-4 py-8 sm:px-8">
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
          {route.page === "guards" && <GuardTemplatesPage meta={meta} />}
          {route.page === "notifications" && <NotificationsPage />}
          {route.page === "security" && <SecurityPage status={auth} onChange={setAuth} />}
        </div>
      </main>
      <OperatorRequests onOpenTarget={(id) => go({ page: "target", id, tab: "thunderline" })} />
    </div>
  );
}
