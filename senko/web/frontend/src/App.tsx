import { useEffect, useState } from "react";
import { FolderKanban, Settings, Zap } from "lucide-react";
import { api, type Meta } from "./api";
import LlmSettingsPage from "./LlmSettingsPage";
import NewProjectPage from "./NewProjectPage";
import { ProjectDetailPage, ProjectsPage } from "./ProjectsPage";
import { cx } from "./ui";

type Route =
  | { page: "projects" }
  | { page: "new" }
  | { page: "project"; id: string; autoStart?: boolean }
  | { page: "settings" };

function parseHash(): Route {
  const [page, id] = window.location.hash.replace(/^#\/?/, "").split("/");
  if (page === "new") return { page: "new" };
  if (page === "settings") return { page: "settings" };
  if (page === "project" && id) return { page: "project", id };
  return { page: "projects" };
}

function toHash(route: Route): string {
  if (route.page === "project") return `#/project/${route.id}`;
  return `#/${route.page}`;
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
  };

  const nav = [
    { id: "projects", label: "Projects", icon: FolderKanban, active: route.page !== "settings" },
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
            <button onClick={() => go({ page: "projects" })}>Projects</button>
            <button onClick={() => go({ page: "settings" })}>Settings</button>
          </div>
        </div>
        <div className="mx-auto max-w-5xl px-4 py-8 sm:px-8">
          {route.page === "projects" && (
            <ProjectsPage onNew={() => go({ page: "new" })} onOpen={(id) => go({ page: "project", id })} />
          )}
          {route.page === "new" && (
            <NewProjectPage
              meta={meta}
              onOpenSettings={() => go({ page: "settings" })}
              onCreated={(id, startNow) => go({ page: "project", id, autoStart: startNow })}
            />
          )}
          {route.page === "project" && (
            <ProjectDetailPage
              key={route.id}
              projectId={route.id}
              autoStart={route.autoStart === true}
              onDeleted={() => go({ page: "projects" })}
            />
          )}
          {route.page === "settings" && <LlmSettingsPage meta={meta} />}
        </div>
      </main>
    </div>
  );
}
