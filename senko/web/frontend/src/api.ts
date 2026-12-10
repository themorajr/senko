export type Problem = { field: string; message: string };

export interface Meta {
  guard_templates: { id: string; label: string; description: string }[];
  run_levels: { id: string; label: string; max_turns: number; needs_goal: boolean }[];
  thinking_levels: string[];
  providers: string[];
}

export interface LlmSettings {
  gateway_url: string;
  provider: string;
  thinking_level: string;
  models: string[];
  default_model: string;
  fetched_at: string | null;
  api_key_set: boolean;
  api_key_hint: string;
}

export interface ProjectDraft {
  name: string;
  scope: string[];
  exclude: string[];
  guard_template: string;
  run_level: string;
  goal: string | null;
  model: string;
  notes: string | null;
}

export interface Run {
  id: string;
  project_id: string;
  status: string;
  max_turns: number;
  model: string;
  run_name: string | null;
  exit_code: number | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
}

export interface Project extends ProjectDraft {
  id: string;
  created_at: string;
  runs?: Run[];
}

export class ApiError extends Error {
  problems: Problem[];
  constructor(message: string, problems: Problem[] = []) {
    super(message);
    this.problems = problems;
  }
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
  });
  if (res.status === 204) return undefined as T;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = (data as { detail?: unknown }).detail;
    if (Array.isArray(detail) && detail.every((d) => d && typeof d.message === "string")) {
      throw new ApiError("Please fix the highlighted fields.", detail as Problem[]);
    }
    if (Array.isArray(detail)) {
      // FastAPI request validation errors
      const problems = detail.map((d: { loc?: unknown[]; msg?: string }) => ({
        field: String(d.loc?.[d.loc.length - 1] ?? "form"),
        message: String(d.msg ?? "Invalid value"),
      }));
      throw new ApiError("Please fix the highlighted fields.", problems);
    }
    throw new ApiError(typeof detail === "string" ? detail : `Request failed (${res.status})`);
  }
  return data as T;
}

export const api = {
  meta: () => call<Meta>("GET", "/api/meta"),
  getLlm: () => call<LlmSettings>("GET", "/api/settings/llm"),
  saveLlm: (body: Partial<LlmSettings> & { api_key?: string }) =>
    call<LlmSettings>("PUT", "/api/settings/llm", body),
  fetchModels: (body: { gateway_url?: string; api_key?: string; provider?: string }) =>
    call<LlmSettings>("POST", "/api/settings/llm/fetch-models", body),
  parseInstruction: (text: string) =>
    call<{ project: ProjectDraft; problems: Problem[] }>("POST", "/api/instructions/parse", { text }),
  projects: () => call<Project[]>("GET", "/api/projects"),
  project: (id: string) => call<Project>("GET", `/api/projects/${id}`),
  createProject: (body: ProjectDraft) => call<Project>("POST", "/api/projects", body),
  deleteProject: (id: string) => call<void>("DELETE", `/api/projects/${id}`),
  startRun: (projectId: string) => call<Run>("POST", `/api/projects/${projectId}/runs`),
  stopRun: (runId: string) => call<Run>("POST", `/api/runs/${runId}/stop`),
  runSummary: (runId: string) =>
    call<Record<string, unknown>>("GET", `/api/runs/${runId}/data/summary`),
};
