import { useEffect, useState } from "react";
import { Bell, BookOpen, Building2, LogOut, Menu, Scale, PanelLeftClose, PanelLeftOpen, Search, Settings, Shield, ShieldAlert, ShieldCheck, X, Zap } from "lucide-react";
import { api, LOGIN_EVENT, type AupStatus, type AuthStatus, type Meta } from "./api";
import { AupDialog, AupGate } from "./Aup";
import SecurityPage, { LoginPage } from "./SecurityPage";
import GuardTemplatesPage from "./GuardTemplatesPage";
import LlmSettingsPage from "./LlmSettingsPage";
import NewTargetPage from "./NewTargetPage";
import NotificationsPage from "./NotificationsPage";
import OperatorRequests from "./OperatorRequests";
import CommandPalette, { type Jump } from "./CommandPalette";
import TenantSidebar from "./TenantSidebar";
import Toasts from "./Toasts";
import SkillsPage from "./SkillsPage";
import TargetPage, { type Tab as TargetTab } from "./TargetPage";
import TenantPage, { type TenantTab } from "./TenantPage";
import TenantsPage from "./TenantsPage";
import { Overlay, cx } from "./ui";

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
const TARGET_TABS: TargetTab[] = ["overview", "findings", "assets", "coverage", "board", "flow", "live", "thunderline", "traffic", "tools", "runs"];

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

type NavId = "tenants" | "skills" | "guards" | "notifications" | "settings" | "security";
const NON_TENANT: Route["page"][] = ["settings", "skills", "notifications", "security", "guards"];
const RAIL_KEY = "senko.navRail";

export default function App() {
  const [route, setRoute] = useState<Route>(parseHash);
  // The side menu can fold down to an icon rail to give run views more room.
  const [rail, setRailState] = useState(() => localStorage.getItem(RAIL_KEY) === "1");
  const setRail = (on: boolean) => {
    setRailState(on);
    localStorage.setItem(RAIL_KEY, on ? "1" : "0");
  };
  const [palette, setPalette] = useState(false);
  // The side menu as a drawer on a phone. Any navigation closes it.
  const [menu, setMenu] = useState(false);
  useEffect(() => setMenu(false), [route]);
  // Inside a client (its dashboard, a new target or one of its targets) the side menu
  // turns into that client's folder. A target page only knows its id, so look up its tenant.
  const [targetTenant, setTargetTenant] = useState<Record<string, string>>({});
  const routeTargetId = route.page === "target" ? route.id : null;
  useEffect(() => {
    if (!routeTargetId || targetTenant[routeTargetId]) return;
    api
      .target(routeTargetId)
      .then((t) => setTargetTenant((m) => ({ ...m, [routeTargetId]: t.tenant_id })))
      .catch(() => undefined);
  }, [routeTargetId, targetTenant]);
  const folderTenant =
    route.page === "tenant" ? route.id : route.page === "new-target" ? route.tenantId : routeTargetId ? targetTenant[routeTargetId] ?? null : null;
  // Ctrl/⌘ + K opens the jump palette from anywhere.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setPalette((v) => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);
  const isMac = typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);
  const [meta, setMeta] = useState<Meta | null>(null);
  const [auth, setAuth] = useState<AuthStatus | null>(null);
  const signedIn = !!auth && auth.authenticated;
  // The server did not answer the first question ("am I signed in?"): say so and ask again.
  const [offline, setOffline] = useState(false);
  useEffect(() => {
    if (auth) return;
    let alive = true;
    const ask = () =>
      api
        .authStatus()
        .then((a) => alive && setAuth(a))
        .catch(() => alive && setOffline(true));
    void ask();
    const timer = setInterval(ask, 3000);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [auth]);

  useEffect(() => {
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

  // Acceptable Use Policy: accepted once before the first run (the API refuses runs until then).
  const [aup, setAup] = useState<AupStatus | null>(null);
  const [aupChecked, setAupChecked] = useState(false);
  const [aupOpen, setAupOpen] = useState(false);
  useEffect(() => {
    if (!signedIn) return;
    api
      .aup()
      .then(setAup)
      .catch(() => setAup(null))
      .finally(() => setAupChecked(true));
  }, [signedIn]);

  // The main column scrolls (not the window): a new page, also one reached with Back, starts at the top.
  const scrollKey = route.page === "tenant" || route.page === "target" ? `${route.page}:${route.id}` : route.page;
  useEffect(() => {
    document.getElementById("senko-main")?.scrollTo(0, 0);
  }, [scrollKey]);

  const go = (next: Route) => {
    setRoute(next);
    const hash = toHash(next);
    if (window.location.hash !== hash) window.history.pushState(null, "", hash);
  };
  const jump = (j: Jump) => go(j.page === "tenant" ? { page: "tenant", id: j.id, tab: "dashboard" } : j);

  const nav: { id: NavId; label: string; icon: typeof Building2; active: boolean }[][] = [
    [{ id: "tenants", label: "Tenants", icon: Building2, active: !NON_TENANT.includes(route.page) }],
    [
      { id: "skills", label: "Skills", icon: BookOpen, active: route.page === "skills" },
      { id: "guards", label: "Guard templates", icon: ShieldCheck, active: route.page === "guards" },
      { id: "settings", label: "LLM settings", icon: Settings, active: route.page === "settings" },
    ],
    [
      { id: "notifications", label: "Notifications", icon: Bell, active: route.page === "notifications" },
      { id: "security", label: "Security", icon: Shield, active: route.page === "security" },
    ],
  ];
  const groupNames = ["Work", "Engine", "System"];
  const navGroups = (iconsOnly: boolean) =>
    nav.map((group, gi) => (
      <div key={gi} className="space-y-0.5">
        {iconsOnly ? (
          gi > 0 && <div className="mx-2 mb-2 border-t border-line" />
        ) : (
          <p className="px-3 pb-1 text-[11px] font-medium text-slate-600">{groupNames[gi]}</p>
        )}
        {group.map((item) => (
          <button
            key={item.id}
            onClick={() => go({ page: item.id })}
            title={iconsOnly ? item.label : undefined}
            aria-label={iconsOnly ? item.label : undefined}
            aria-current={item.active ? "page" : undefined}
            className={cx(
              "relative flex w-full items-center gap-2.5 rounded-lg py-2 font-display text-[14px] font-medium",
              iconsOnly ? "justify-center px-0" : "px-3",
              item.active ? "bg-bolt/10 text-bolt-bright" : "text-slate-400 hover:bg-white/[0.04] hover:text-white"
            )}
          >
            {item.active && <span aria-hidden className="absolute -left-3 top-1.5 bottom-1.5 w-[3px] rounded-r bg-bolt shadow-[0_0_10px_rgba(31,182,255,0.9)]" />}
            <item.icon className="h-[18px] w-[18px] shrink-0" />
            {!iconsOnly && item.label}
          </button>
        ))}
      </div>
    ));
  const tenantFolder = (iconsOnly: boolean) =>
    folderTenant && (
      <TenantSidebar
        key={folderTenant}
        tenantId={folderTenant}
        rail={iconsOnly}
        activeTargetId={routeTargetId}
        activeView={route.page === "tenant" ? route.tab : route.page === "new-target" ? "new-target" : "target"}
        onBack={() => go({ page: "tenants" })}
        onDashboard={(tab) => go({ page: "tenant", id: folderTenant, tab })}
        onOpenTarget={(id) => go({ page: "target", id })}
        onNewTarget={() => go({ page: "new-target", tenantId: folderTenant })}
      />
    );

  if (!auth)
    return (
      <div className="senko-backdrop grid min-h-dvh place-items-center p-4">
        {offline && (
          <div role="alert" className="w-full max-w-md rounded-xl border border-line-strong bg-panel p-6">
            <h1 className="text-lg text-white">Senko's server does not answer</h1>
            <p className="mt-2 text-sm text-slate-400">
              It may still be starting. This page tries again every few seconds and opens by itself. If it stays like this, check
              that the api container is up.
            </p>
          </div>
        )}
      </div>
    );
  if (!signedIn) return <LoginPage status={auth} onDone={setAuth} />;
  if (!aupChecked) return <div className="senko-backdrop min-h-full" />;
  if (aup && !aup.accepted) return <AupGate status={aup} onAccepted={setAup} />;

  // A new page fades in; switching tabs inside a page animates only the tab panel.
  const pageKey = scrollKey;

  // Forms and settings read best at a set width; everything else uses the whole screen.
  const narrow = ["new-target", "settings", "notifications", "security", "guards"].includes(route.page);

  return (
    <div className="flex h-dvh overflow-hidden">
      <button
        onClick={() => document.getElementById("senko-main")?.focus()}
        className="sr-only z-[60] rounded-lg bg-bolt px-3 py-2 font-display text-sm font-semibold text-black focus:not-sr-only focus:fixed focus:left-3 focus:top-3 focus:px-3 focus:py-2"
      >
        Skip to content
      </button>
      <aside
        className={cx(
          "hidden h-dvh shrink-0 flex-col border-r border-line bg-[#04060a]/90 backdrop-blur md:flex",
          rail ? "w-[68px] px-2.5 py-4" : "w-60 px-3 py-4"
        )}
      >
        <div className={cx("mb-6 flex h-9 items-center gap-2.5", rail ? "justify-center" : "px-2.5")}>
          <span className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-bolt/40 bg-bolt/10">
            <Zap className="bolt-glow h-[18px] w-[18px] text-bolt" />
          </span>
          {!rail && (
            <span className="leading-none">
              <span className="block font-display text-[19px] font-bold tracking-[0.04em] text-white">Senko</span>
              <span className="mt-0.5 block text-[11px] text-slate-500">AI pentest console</span>
            </span>
          )}
        </div>
        <button
          onClick={() => setPalette(true)}
          aria-label="Search and jump (Ctrl K)"
          title={rail ? "Search and jump (Ctrl K)" : undefined}
          className={cx(
            "mb-5 flex h-9 w-full items-center gap-2 rounded-lg border border-line-strong bg-ink/70 text-[13px] text-slate-500 hover:border-bolt/60 hover:text-slate-200",
            rail ? "justify-center" : "px-3"
          )}
        >
          <Search className="h-4 w-4 shrink-0" aria-hidden />
          {!rail && (
            <>
              <span className="flex-1 text-left">Jump to…</span>
              <kbd className="rounded border border-line-strong px-1.5 font-mono text-[10px] text-slate-500">{isMac ? "⌘K" : "Ctrl K"}</kbd>
            </>
          )}
        </button>
        {folderTenant ? (
          tenantFolder(rail)
        ) : (
          <nav className="flex-1 space-y-5 overflow-y-auto" aria-label="Main">
            {navGroups(rail)}
          </nav>
        )}
        {folderTenant && (
          <div className={cx("mt-3 flex border-t border-line pt-3", rail ? "flex-col items-center gap-1" : "items-center justify-between px-1")} aria-label="Settings">
            {nav.slice(1).flat().map((item) => (
              <button
                key={item.id}
                onClick={() => go({ page: item.id })}
                title={item.label}
                aria-label={item.label}
                className="grid h-8 w-8 place-items-center rounded-lg text-slate-500 hover:bg-white/[0.05] hover:text-white"
              >
                <item.icon className="h-4 w-4" />
              </button>
            ))}
          </div>
        )}
        <div className="space-y-1 border-t border-line pt-3">
          {auth.enabled && (
            <button
              onClick={() => api.logout().then(setAuth)}
              title={rail ? "Sign out" : undefined}
              aria-label="Sign out"
              className={cx("flex w-full items-center gap-2.5 rounded-lg py-2 text-sm text-slate-500 hover:bg-white/[0.04] hover:text-white", rail ? "justify-center" : "px-3")}
            >
              <LogOut className="h-4 w-4" /> {!rail && "Sign out"}
            </button>
          )}
          <button
            onClick={() => setRail(!rail)}
            title={rail ? "Expand the menu" : "Collapse the menu"}
            aria-label={rail ? "Expand the menu" : "Collapse the menu"}
            aria-expanded={!rail}
            className={cx("flex w-full items-center gap-2.5 rounded-lg py-2 text-sm text-slate-500 hover:bg-white/[0.04] hover:text-white", rail ? "justify-center" : "px-3")}
          >
            {rail ? <PanelLeftOpen className="h-4 w-4" /> : <PanelLeftClose className="h-4 w-4" />} {!rail && "Collapse"}
          </button>
          <button
            onClick={() => setAupOpen(true)}
            title={rail ? "Acceptable use" : undefined}
            aria-label="Acceptable use"
            className={cx("flex w-full items-center gap-2.5 rounded-lg py-2 text-sm text-slate-500 hover:bg-white/[0.04] hover:text-white", rail ? "justify-center" : "px-3")}
          >
            <Scale className="h-4 w-4" /> {!rail && "Acceptable use"}
          </button>
          {!rail && (
            <p className="px-3 pt-2 text-[11px] leading-relaxed text-slate-600">
              Modified by Kaolat
              <br />
              Based on Strix (Apache-2.0)
              <br />
              Authorized testing only
            </p>
          )}
        </div>
      </aside>

      <main id="senko-main" tabIndex={-1} className="flex min-w-0 flex-1 flex-col overflow-y-auto focus:outline-none">
        <div className="sticky top-0 z-30 flex shrink-0 items-center gap-2 border-b border-line bg-ink/90 px-4 py-3 backdrop-blur md:hidden">
          <button
            onClick={() => setMenu(true)}
            aria-label="Open the menu"
            aria-expanded={menu}
            className="-ml-1.5 grid h-9 w-9 place-items-center rounded-lg text-slate-300 hover:text-white"
          >
            <Menu className="h-5 w-5" />
          </button>
          <Zap className="h-5 w-5 text-bolt" />
          <span className="font-display font-bold">Senko</span>
          <button onClick={() => setPalette(true)} aria-label="Search and jump" className="ml-auto grid h-9 w-9 place-items-center rounded-lg text-slate-400 hover:text-white">
            <Search className="h-4 w-4" />
          </button>
        </div>
        {!auth.enabled && route.page !== "security" && (
          <button
            onClick={() => go({ page: "security" })}
            className="flex w-full shrink-0 items-center gap-2 border-b border-amber-500/25 bg-amber-500/[0.07] px-4 py-2 text-left text-xs text-amber-200 hover:bg-amber-500/15 sm:px-6 lg:px-8 2xl:px-12"
          >
            <ShieldAlert className="h-4 w-4 shrink-0" />
            No admin password: anyone who can reach this port can use Senko. Set one on the Security page.
          </button>
        )}
        {/* A page that marks itself .senko-fit (target run views) gets exactly the screen height and
            scrolls inside its panels; every other page grows and scrolls this main column. */}
        <div
          key={pageKey}
          className={cx(
            "senko-page flex flex-1 flex-col px-4 py-6 sm:px-6 lg:px-8 2xl:px-12 has-[.senko-fit]:py-4 lg:has-[.senko-fit]:min-h-0",
            narrow && "max-w-[1180px]"
          )}
        >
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
              key={route.id}
              targetId={route.id}
              autoStart={route.autoStart === true}
              tab={route.tab ?? (route.autoStart ? "flow" : "overview")}
              onTab={(tab) => go({ page: "target", id: route.id, tab })}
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
      {menu && (
        <Overlay className="z-50 flex bg-black/60 md:hidden" onClose={() => setMenu(false)}>
          <div role="dialog" aria-modal="true" aria-label="Menu" className="flex h-full w-72 max-w-[85vw] flex-col gap-5 overflow-y-auto border-r border-line bg-[#04060a] px-3 py-4">
            <div className="flex items-center gap-2.5 px-2.5">
              <Zap className="h-5 w-5 text-bolt" />
              <span className="font-display font-bold">Senko</span>
              <button onClick={() => setMenu(false)} aria-label="Close the menu" className="ml-auto rounded p-1 text-slate-400 hover:bg-white/5 hover:text-white">
                <X className="h-5 w-5" />
              </button>
            </div>
            {folderTenant && <div className="flex max-h-[60dvh] shrink-0 flex-col">{tenantFolder(false)}</div>}
            <nav className="space-y-5" aria-label="Main">
              {navGroups(false)}
            </nav>
            <div className="space-y-1 border-t border-line pt-3">
              {auth.enabled && (
                <button onClick={() => api.logout().then(setAuth)} className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-slate-400 hover:text-white">
                  <LogOut className="h-4 w-4" /> Sign out
                </button>
              )}
              <button
                onClick={() => {
                  setMenu(false);
                  setAupOpen(true);
                }}
                className="flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm text-slate-400 hover:text-white"
              >
                <Scale className="h-4 w-4" /> Acceptable use
              </button>
            </div>
          </div>
        </Overlay>
      )}
      {aupOpen && <AupDialog onClose={() => setAupOpen(false)} />}
      <CommandPalette open={palette} onClose={() => setPalette(false)} onJump={jump} />
      {/* Bottom right and a little up: clear of the page's own buttons (top right) and of Send (bottom). */}
      <div className="pointer-events-none fixed bottom-24 right-4 z-[55] flex w-[360px] max-w-[calc(100vw-2rem)] flex-col items-end gap-2">
        <Toasts onOpenTarget={(id, tab) => go({ page: "target", id, tab })} />
        <OperatorRequests onOpenTarget={(id) => go({ page: "target", id, tab: "thunderline" })} />
      </div>
    </div>
  );
}
