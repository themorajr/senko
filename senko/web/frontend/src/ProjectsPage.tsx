import { useCallback, useEffect, useState } from "react";
import { Play, Plus, Square, Trash2 } from "lucide-react";
import { api, ApiError, type Project } from "./api";
import { Button, Card, ErrorBox, StatusPill } from "./ui";

const ACTIVE = new Set(["queued", "running", "stopping"]);

export function ProjectsPage({
  onNew,
  onOpen,
}: {
  onNew: () => void;
  onOpen: (id: string) => void;
}) {
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api.projects().then(setProjects).catch((e) => setError(String(e.message ?? e)));
  }, []);

  return (
    <div className="space-y-6">
      <div className="flex items-end justify-between">
        <div>
          <h1 className="text-2xl font-semibold text-white">Projects</h1>
          <p className="mt-1 text-sm text-slate-400">Each project is one scope you can run many times.</p>
        </div>
        <Button onClick={onNew}>
          <Plus className="h-4 w-4" /> New project
        </Button>
      </div>
      <ErrorBox message={error} />
      {projects && projects.length === 0 && (
        <Card className="text-center text-sm text-slate-400">No projects yet. Create the first one.</Card>
      )}
      <div className="grid gap-3">
        {projects?.map((p) => (
          <button
            key={p.id}
            onClick={() => onOpen(p.id)}
            className="rounded-xl border border-line bg-panel p-4 text-left transition-colors hover:border-bolt/60"
          >
            <div className="flex items-center justify-between gap-3">
              <span className="font-medium text-white">{p.name}</span>
              <span className="text-xs text-slate-500">{p.run_level} · {p.guard_template}</span>
            </div>
            <div className="mt-1 truncate font-mono text-xs text-slate-400">{p.scope.join("  ·  ")}</div>
          </button>
        ))}
      </div>
    </div>
  );
}

export function ProjectDetailPage({
  projectId,
  autoStart,
  onDeleted,
}: {
  projectId: string;
  autoStart: boolean;
  onDeleted: () => void;
}) {
  const [project, setProject] = useState<Project | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [started, setStarted] = useState(false);

  const load = useCallback(() => {
    api.project(projectId).then(setProject).catch((e) => setError(String(e.message ?? e)));
  }, [projectId]);

  const start = useCallback(async () => {
    setBusy(true);
    setError(null);
    try {
      await api.startRun(projectId);
      load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }, [projectId, load]);

  useEffect(() => {
    load();
    const timer = setInterval(load, 3000);
    return () => clearInterval(timer);
  }, [load]);

  useEffect(() => {
    if (autoStart && !started) {
      setStarted(true);
      void start();
    }
  }, [autoStart, started, start]);

  if (!project) return <ErrorBox message={error} />;
  const running = project.runs?.some((r) => ACTIVE.has(r.status));

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold text-white">{project.name}</h1>
          <p className="mt-1 text-sm text-slate-400">
            Guard: {project.guard_template} · Level: {project.run_level} · Model: {project.model}
          </p>
        </div>
        <div className="flex gap-2">
          <Button
            kind="danger"
            disabled={running || busy}
            onClick={async () => {
              await api.deleteProject(project.id).catch((e) => setError(String(e.message ?? e)));
              onDeleted();
            }}
          >
            <Trash2 className="h-4 w-4" /> Delete
          </Button>
          <Button onClick={start} disabled={busy || running}>
            <Play className="h-4 w-4" /> Start run
          </Button>
        </div>
      </div>
      <ErrorBox message={error} />

      <div className="grid gap-3 md:grid-cols-2">
        <Card>
          <p className="text-xs font-semibold uppercase tracking-wide text-bolt">Scope</p>
          <ul className="mt-2 space-y-1 font-mono text-sm text-slate-200">
            {project.scope.map((s) => <li key={s}>{s}</li>)}
          </ul>
        </Card>
        <Card>
          <p className="text-xs font-semibold uppercase tracking-wide text-red-300">Exclude</p>
          <ul className="mt-2 space-y-1 font-mono text-sm text-slate-200">
            {project.exclude.length ? project.exclude.map((s) => <li key={s}>{s}</li>) : <li className="text-slate-500">Nothing excluded</li>}
          </ul>
        </Card>
      </div>
      {project.goal && (
        <Card>
          <p className="text-xs font-semibold uppercase tracking-wide text-bolt">Goal</p>
          <p className="mt-2 text-sm text-slate-200">{project.goal}</p>
        </Card>
      )}

      <div className="space-y-2">
        <h2 className="text-lg font-semibold text-white">Runs</h2>
        {!project.runs?.length && <p className="text-sm text-slate-500">No runs yet.</p>}
        {project.runs?.map((r) => (
          <div key={r.id} className="rounded-lg border border-line bg-panel px-4 py-3">
          <div className="flex flex-wrap items-center gap-3">
            <StatusPill status={r.status} />
            <span className="font-mono text-xs text-slate-400">{r.run_name ?? r.id}</span>
            <span className="text-xs text-slate-500">{r.max_turns} turns · {r.model}</span>
            <span className="ml-auto text-xs text-slate-500">{new Date(r.created_at).toLocaleString()}</span>
            {ACTIVE.has(r.status) && r.status !== "stopping" && (
              <Button kind="danger" onClick={() => api.stopRun(r.id).then(load).catch((e) => setError(String(e.message ?? e)))}>
                <Square className="h-3.5 w-3.5" /> Stop
              </Button>
            )}
          </div>
          {r.status === "failed" && r.error && (
            <pre className="mt-3 max-h-48 overflow-auto whitespace-pre-wrap rounded-md bg-black/60 p-3 font-mono text-xs text-red-300">
              {r.error}
            </pre>
          )}
          </div>
        ))}
        <p className="text-xs text-slate-500">The live agent view for each run arrives in STEP 4.</p>
      </div>
    </div>
  );
}
