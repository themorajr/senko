export type Problem = { field: string; message: string };

export interface Meta {
  guard_templates: { id: string; label: string; description: string }[];
  run_levels: { id: string; label: string; max_turns: number; needs_goal: boolean }[];
  thinking_levels: string[];
  providers: string[];
  otp_modes?: string[];
  sources?: { root: string; label: string; exists: boolean };
  notify_min_severities?: string[];
  run_modes?: RunMode[];
  board_roles?: string[];
  database?: "postgres" | "sqlite";
  finding_statuses?: { id: FindingStatus; label: string }[];
}

export type FindingStatus = "open" | "retest" | "fixed" | "accepted_risk" | "false_positive";

export const FINDING_STATUSES: { id: FindingStatus; label: string }[] = [
  { id: "open", label: "Open" },
  { id: "retest", label: "Retest" },
  { id: "fixed", label: "Fixed" },
  { id: "accepted_risk", label: "Accepted risk" },
  { id: "false_positive", label: "False positive" },
];

export interface AuthStatus {
  enabled: boolean;
  authenticated: boolean;
  env_managed: boolean;
  set_at: string | null;
  session_hours: number;
  min_length: number;
  /** No password yet: the API is locked until one is set with the server's setup token. */
  setup_required: boolean;
  /** SENKO_ALLOW_NO_PASSWORD=1 on the server: running without a password is allowed. */
  open_allowed: boolean;
}

/** Acceptable Use Policy acceptance (ACCEPTABLE_USE.md). Runs cannot start until accepted. */
export interface AupStatus {
  version: string;
  accepted: boolean;
  accepted_at: string | null;
  /** SENKO_AUP_ACCEPTED=1 on the server. */
  env_managed: boolean;
}

export interface TrafficRow {
  id: string;
  seq: number;
  at: string | null;
  method: string;
  scheme: string;
  host: string;
  port: number;
  path: string;
  query: string;
  source: string;
  status: number | null;
  length: number | null;
  ms: number | null;
  url: string;
  status_class: string;
  in_scope: boolean | null;
  has_raw?: boolean;
}

export interface TrafficPage {
  run_id: string;
  run_status: string;
  ready: boolean;
  matched: number;
  offset: number;
  requests: TrafficRow[];
  summary: {
    total: number;
    out_of_scope: number;
    methods: Record<string, number>;
    status: Record<string, number>;
    hosts: { host: string; count: number }[];
  };
}

export type TrafficRequest = TrafficRow & { raw: { request: string; response: string } | null };

export type RunMode = "mission" | "strix" | "blackboard";

export interface NotifySettings {
  enabled: boolean;
  min_severity: "critical" | "high";
  on_run_finished: boolean;
  on_run_failed: boolean;
  mention: string;
  public_url: string;
  public_url_env: string;
  webhook_set: boolean;
  webhook_hint: string;
  status: { last_ok_at?: string | null; last_error?: string; last_error_at?: string | null };
}

export type NotifySettingsIn = Omit<NotifySettings, "public_url_env" | "webhook_set" | "webhook_hint" | "status"> & {
  webhook_url?: string;
  webhook_clear?: boolean;
};

export interface SourceDir {
  name: string;
  path: string;
  hidden: boolean;
  git: boolean;
  project: boolean;
}

export interface SourceListing {
  root: string;
  path: string;
  parent: string | null;
  dirs: SourceDir[];
  truncated: boolean;
  error: string | null;
}

export interface LlmSettings {
  id: string;
  name: string;
  gateway_url: string;
  provider: string;
  thinking_level: string;
  models: string[];
  default_model: string;
  fetched_at: string | null;
  api_key_set: boolean;
  api_key_hint: string;
  provider_routing: string;
  api_style: string;
  small_model?: boolean;
}

/** Test connection on an LLM profile: one "ping" to the model, sent as a run would send it. */
export interface LlmPing {
  ok: boolean;
  model: string;
  reply?: string;
  ms?: number;
  input_tokens?: number;
  output_tokens?: number;
  message?: string;
  detail?: string;
  status?: number | null;
}

/** Test connection on a target: what a scan would find there. No LLM is used. */
export interface TargetTest {
  target: string;
  level: "ok" | "warn" | "fail";
  message: string;
  state: "page" | "open" | "unreachable";
  /** "sandbox" = from the scan sandbox's network; "server" = from the Senko server itself. */
  from: "sandbox" | "server";
  url?: string;
  final_url?: string;
  addresses?: string[];
  title?: string;
  server?: string;
  ms?: number;
  tls?: string;
  detail?: string;
  /** JPEG, base64. */
  image?: string;
  image_error?: string;
}

export type WebSearchProvider = "searxng" | "auto" | "openrouter" | "exa" | "perplexity" | "off";

export interface WebSearchSettings {
  provider: WebSearchProvider;
  profile_id: string;
  model: string;
  max_results: number;
  searxng_url: string;
  /** The server's SENKO_SEARXNG_URL (docker-compose service), used when searxng_url is empty. */
  searxng_default?: string;
  api_key_set: boolean;
  api_key_hint: string;
}

export type WebSearchIn = Omit<WebSearchSettings, "api_key_set" | "api_key_hint" | "searxng_default"> & {
  api_key?: string;
  api_key_clear?: boolean;
};

export type NoiseLevel = "quiet" | "balanced" | "aggressive";

export const NOISE_LEVELS: { id: NoiseLevel; label: string; hint: string }[] = [
  { id: "quiet", label: "Quiet", hint: "Production or fragile systems: ~2 requests/s, no brute force; masscan, hydra and fast nmap are blocked." },
  { id: "balanced", label: "Balanced", hint: "The default: ~10 requests/s and rate-limited scanners." },
  { id: "aggressive", label: "Aggressive", hint: "Test or staging systems: tool defaults, full scans allowed (still no DoS)." },
];

export interface GuardTemplate {
  id: string;
  name: string;
  description: string;
  mode: string;
  exclude: string[];
  notes: string;
  /** v0.9.0f: "" = leave the target's noise profile as it is. */
  noise?: NoiseLevel | "";
  created_at?: string;
  updated_at?: string;
}

export type GuardTemplateIn = Omit<GuardTemplate, "id" | "created_at" | "updated_at">;

export const SEVERITIES = ["critical", "high", "medium", "low", "info"] as const;
export type Severity = (typeof SEVERITIES)[number];
export type SeverityCounts = Record<Severity, number>;

export interface TargetDraft {
  name: string;
  scope: string[];
  exclude: string[];
  guard_template: string;
  run_level: string;
  goal: string | null;
  model: string;
  notes: string | null;
  bulk: boolean;
  llm_profile_id?: string | null;
  budget_usd?: number;
  whitebox?: boolean;
  source_dir?: string;
  source_read_only?: boolean;
  /** Mission runs: workers the Planner may run at once (1-8, default 3). */
  max_workers?: number;
  /** v0.9.0d: "pool" = Cortex queues tasks and Senko starts Strikers; "cortex" = Cortex spawns. */
  spawn_mode?: "pool" | "cortex";
  striker_turns?: number;
  striker_minutes?: number;
  /** v0.9.0f: how loud the agents may be (prompt rules; Quiet blocks the loudest tools). */
  noise?: NoiseLevel;
  /** v0.9.0h: backup LLM profile ids, tried in order when the main one is out of credit or down. */
  llm_fallbacks?: string[];
  /** Only test between these times of day; empty = any time. */
  test_window?: TestWindow | null;
  /** Sent on save. Secrets: omit (undefined) to keep the stored value. */
  auth?: AuthIn | null;
  auth_clear?: AuthSecret[];
}

export interface TestWindow {
  start: string; // "23:00"
  end: string; // "03:00" (before start = crosses midnight)
  tz: string; // IANA zone, e.g. "Asia/Bangkok"
}

export type OtpMode = "none" | "totp" | "operator";
export type AuthSecret = "password" | "cookies" | "headers" | "totp_secret";

/** What the server returns: secrets are never sent back, only whether they are set. */
export interface AuthPublic {
  login_url: string;
  instructions: string;
  username: string;
  otp_mode: OtpMode;
  password_set: boolean;
  cookies_set: boolean;
  headers_set: boolean;
  totp_secret_set: boolean;
  enabled: boolean;
}

export interface AuthIn {
  login_url: string;
  instructions: string;
  username: string;
  otp_mode: OtpMode;
  password?: string;
  cookies?: string;
  headers?: string;
  totp_secret?: string;
}

export interface InputRequest {
  id: string;
  agent_id: string | null;
  agent_name: string | null;
  question: string;
  kind: "otp" | "captcha" | "text" | "decision";
  status: "pending" | "answered" | "timeout" | "expired" | "cancelled";
  options?: string[];
  default_option?: string;
  created_at: string;
  expires_at: string;
  timeout_seconds: number;
  seconds_left?: number;
  /** Decisions: "extend", "budget" (Senko asks at 90% of the LLM budget), ... */
  decision_kind?: string;
  /** Budget decisions: the operator may type their own amount. */
  custom_amount?: boolean;
  closed_at?: string;
  run_id?: string;
  target_id?: string;
  target_name?: string;
  tenant_name?: string;
}

export interface ChatEntry {
  id: string;
  role: "operator" | "agent";
  kind: "chat" | "steer" | "reply" | "request";
  agent_id: string | null;
  agent_name?: string | null;
  reply_to?: string | null;
  message: string;
  status?: "queued" | "delivered" | "rejected";
  error?: string | null;
  request?: InputRequest;
  created_at: string | null;
}

export interface Chat {
  run_id: string;
  run_status: string;
  active: boolean;
  ready: boolean;
  messages: ChatEntry[];
}

export interface Finding {
  id: string;
  title: string;
  /** Mission runs: "reported" until a Verifier checked it, then "verified" or "false_positive". */
  verification?: "reported" | "verified" | "false_positive" | "unverified";
  severity: Severity;
  cvss: number | null;
  target: string | null;
  endpoint: string | null;
  method: string | null;
  timestamp: string | null;
  run_id?: string;
  target_id?: string;
  target_name?: string;
  /** STEP 8: the operator's status, tracked per target across runs by `fkey`. */
  fkey?: string;
  status?: FindingStatus;
  status_note?: string;
  status_at?: string | null;
  /** Register view (all runs) only. */
  first_seen?: string | null;
  last_seen?: string | null;
  seen_in?: number;
  retest_result?: "reproduced" | "not_reproduced";
  /** Mission/Blackboard runs: the Grid finding behind it, for the Sentinel Verify button. */
  sentinel?: SentinelLink;
  /** v0.9.0e: live = shown with recorded traffic, static = source code only. */
  proof_basis?: "live" | "static" | "";
  cwe?: string | null;
  parameter?: string | null;
  /** v0.9.0e: evidence links (recorded requests) bound to this finding. */
  evidence?: { count: number; roles?: EvidenceRole[]; latest?: string };
}

export type EvidenceRole = "baseline" | "proof" | "verification" | "supporting";

export interface EvidenceItem {
  id: string;
  run_id: string;
  owner_run_id: string;
  finding_id: string;
  fkey: string;
  role: EvidenceRole;
  request_id: string;
  method: string;
  url: string;
  status: number | null;
  sha256: string;
  note: string;
  agent: string;
  source: "agent" | "sentinel" | "operator";
  created_at: string;
  request?: string;
  response?: string;
  missing?: boolean;
}

export interface SentinelLink {
  run_id: string;
  finding_id: string;
  verdict: "" | "verified" | "unverified" | "false_positive";
  verifiable: boolean;
  verify_run: BoardFinding["verify_run"];
}

export interface AssetEndpoint {
  path: string;
  methods: string[];
  params: string[];
  findings: { title: string; severity: Severity; status: string }[];
}

export interface AssetHost {
  host: string;
  endpoints: AssetEndpoint[];
  tech: string[];
  services: string[];
  accounts: number;
}

export interface AssetMap {
  hosts: AssetHost[];
  counts: { hosts: number; endpoints: number; findings: number };
  ignored: { count: number; samples: string[] };
  runs: number;
}

// -- Coverage + run comparison (STEP 7D) -------------------------------------

export type CoverageOutcome = "reported" | "no_issue_found" | "ruled_out" | "not_applicable" | "needs_follow_up";

export interface CoverageEntry {
  surface: string;
  risk_area: string;
  outcome: CoverageOutcome | string;
  open: boolean;
  evidence: string;
  by: string;
  at: string;
}

export interface Coverage {
  run_id: string;
  run_status: string;
  ready: boolean;
  /** true once the run ended and Strix wrote its final coverage record. */
  final: boolean;
  entries: CoverageEntry[];
  gaps: { kind: string; surface: string; risk_area: string; detail: string }[];
  complete?: boolean;
  caveats?: string[];
  outcomes: Record<CoverageOutcome, number>;
  total: number;
  closed: number;
  open: number;
  risk_areas: number;
}

/** v0.9.0i: OWASP WSTG tests a run touched, and the CWE ids of its findings. */
export type WstgState = "finding" | "reviewed" | "not_seen";
export interface WstgCoverage {
  run_id: string;
  source: { source: string; url: string; commit: string; license: string; retrieved?: string };
  totals: Record<WstgState, number>;
  categories: {
    id: string;
    name: string;
    touched: number;
    tests: { id: string; name: string; reference: string; state: WstgState; findings: string[] }[];
  }[];
  cwe: { id: string; count: number; url: string }[];
}

export interface CompareRow {
  id: string;
  mode: RunMode;
  source_scope?: SourceScope;
  status: string;
  model: string;
  started_at: string | null;
  ended_at: string | null;
  duration_s: number | null;
  max_turns: number;
  cost_usd: number | null;
  findings: number;
  severity: Record<Severity, number>;
  verified: number;
  false_positives: number;
  surfaces: number;
  /** null when the run recorded no coverage. */
  still_open: number | null;
  risk_areas: number;
  endpoints: number;
  /** v0.9.0i outcome numbers. */
  with_evidence?: number;
  cost_per_finding?: number | null;
  agents?: number;
  tool_calls?: number;
  tool_errors?: number;
  loops_stopped?: number;
  outcome?: { by_status: Record<string, number>; strikers: number };
}

export interface Run {
  id: string;
  target_id: string;
  status: string;
  max_turns: number;
  model: string;
  run_name: string | null;
  /** Why a paused run waits: "operator", "window" (test window) or "extend" (Main's question). */
  pause_reason?: string;
  llm_profile?: string | null;
  budget_usd?: number;
  cost_usd?: number | null;
  exit_code: number | null;
  error: string | null;
  finding_count?: number;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
  /** "verify": an on-demand Sentinel run that checks one Grid finding of parent_run_id. */
  mode?: RunMode | "verify";
  parent_run_id?: string;
  verify_finding_id?: string;
  /** Whitebox: "changed" = the run reviews only the files that changed since baseline_run_id. */
  source_scope?: SourceScope;
  baseline_run_id?: string;
}

export type SourceScope = "full" | "changed";

/** What a changed-files run of a whitebox target would review now. */
export interface SourceChanges {
  available: boolean;
  /** Why it is not available. */
  reason: string;
  baseline_run_id?: string;
  baseline_run_name?: string | null;
  baseline_at?: string | null;
  added?: number;
  modified?: number;
  deleted?: number;
}

export interface RunBrief {
  id: string;
  status: string;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
  finding_count: number;
  target_id?: string;
  target_name?: string;
}

export interface Tenant {
  id: string;
  name: string;
  contact: string | null;
  notes: string | null;
  created_at: string;
  target_count: number;
  run_count: number;
  active_runs: number;
  /** How many of the active runs are paused. */
  paused_runs: number;
  severity: SeverityCounts;
  finding_count: number;
  last_activity: string | null;
}

export interface Target extends Omit<TargetDraft, "auth"> {
  auth?: AuthPublic;
  id: string;
  tenant_id: string;
  created_at: string;
  run_count: number;
  active: boolean;
  /** Active, but every active run is paused: nothing is working right now. */
  paused: boolean;
  last_run: RunBrief | null;
  severity: SeverityCounts;
  finding_count: number;
  tenant_name?: string;
  runs?: Run[];
}

export interface Dashboard {
  tenant: Tenant;
  severity: SeverityCounts;
  targets_by_risk: { id: string; name: string; severity: SeverityCounts }[];
  never_scanned: number;
  run_status: Record<string, number>;
  timeline: ({ date: string; runs: number } & SeverityCounts)[];
  recent_findings: Finding[];
  recent_runs: RunBrief[];
}

export type FlowNodeType = "start" | "goal" | "intent" | "fact" | "vuln" | "hint";
export type FlowEdgeKind = "spawn" | "handoff" | "message" | "output" | "steer";

export interface FlowNode {
  id: string;
  type: FlowNodeType;
  label: string;
  detail?: string;
  status?: string | null;
  agent_id?: string | null;
  agent_name?: string | null;
  current_tool?: string | null;
  tool_calls?: number;
  items?: string[];
  severity?: Severity;
  cvss?: number | null;
  endpoint?: string | null;
  finding_id?: string;
  source?: "agent" | "operator";
  error?: string | null;
  success?: boolean;
  at?: string | null;
  /** Mission runs: the agent's role (main, planner, worker, verifier). */
  role?: string;
}

export interface FlowEdge {
  id: string;
  source: string;
  target: string;
  kind: FlowEdgeKind;
  label?: string;
}

export interface LiveAgent {
  id: string;
  name: string;
  parent_id: string | null;
  status: string;
  error: string | null;
  task: string;
  skills: string[];
  tool_calls: number;
  current_tool: string | null;
  last_message: string | null;
  finding_count: number;
  /** Mission runs: "main", "planner" or "worker". */
  role?: string;
  first_at: string | null;
  last_at: string | null;
}

export interface Steering {
  id: string;
  agent_id: string | null;
  message: string;
  status: "queued" | "delivered" | "rejected";
  error: string | null;
  created_at?: string;
  processed_at?: string;
}

export interface Flow {
  run_id: string | null;
  run_status?: string;
  active?: boolean;
  ready: boolean;
  run?: { status: string | null; finished: boolean; start_time: string | null; end_time: string | null };
  nodes: FlowNode[];
  edges: FlowEdge[];
  agents: LiveAgent[];
  counts?: Partial<Record<FlowNodeType, number>>;
  steering?: Steering[];
  mode?: RunMode;
}

export interface AgentEvent {
  seq: number;
  kind: "assistant" | "operator" | "tool" | string;
  at: string | null;
  text?: string;
  tool?: string;
  status?: string;
  args?: string;
  result?: string | null;
}

export interface LogEvent extends AgentEvent {
  agent_id: string;
  agent_name: string;
}

export interface RunLog {
  run_id: string;
  run_status: string;
  active: boolean;
  error: string | null;
  engine_log: string | null;
  agents: { id: string; name: string; status: string }[];
  events: LogEvent[];
  truncated: boolean;
}

export interface LlmProfiles {
  default_id: string;
  profiles: LlmSettings[];
}

export type LlmProfileIn = {
  name: string;
  gateway_url: string;
  provider: string;
  thinking_level: string;
  default_model: string;
  provider_routing: string;
  small_model?: boolean;
  api_key?: string;
};

export interface Skill {
  key: string;
  category: string;
  name: string;
  title: string;
  description: string;
  source: "builtin" | "custom";
  locked: boolean;
  internal: boolean;
  enabled: boolean;
  size: number;
  content?: string;
}

export interface SkillList {
  skills: Skill[];
  custom_count: number;
  disabled_count: number;
  running_runs: number;
}

export interface SkillIn {
  category: string;
  name: string;
  description: string;
  content: string;
  replace?: boolean;
}

export class ApiError extends Error {
  problems: Problem[];
  constructor(message: string, problems: Problem[] = []) {
    super(message);
    this.problems = problems;
  }
}

/** Fired when the API answers "login required": the app shows the sign-in page. */
export const LOGIN_EVENT = "senko:login";

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
  });
  if (res.status === 204) return undefined as T;
  const data = await res.json().catch(() => ({}));
  const authDetail = (data as { detail?: unknown }).detail;
  if (res.status === 401 && (authDetail === "login required" || authDetail === "setup required")) {
    window.dispatchEvent(new Event(LOGIN_EVENT));
  }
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
  tools: (targetId?: string, q = "") => {
    const params = new URLSearchParams();
    if (targetId) params.set("target_id", targetId);
    if (q) params.set("q", q);
    return call<{ tools: AgentTool[]; limit: number }>("GET", `/api/tools?${params}`);
  },
  tool: (id: string) => call<AgentToolDetail>("GET", `/api/tools/${id}`),
  toolVersion: (id: string, version: number) => call<AgentToolVersion>("GET", `/api/tools/${id}/versions/${version}`),
  setToolEnabled: (id: string, enabled: boolean) => call<AgentTool>("PUT", `/api/tools/${id}/enabled`, { enabled }),
  deleteTool: (id: string) => call<{ deleted: boolean }>("DELETE", `/api/tools/${id}`),
  meta: () => call<Meta>("GET", "/api/meta"),
  authStatus: () => call<AuthStatus>("GET", "/api/auth/status"),
  login: (password: string) => call<AuthStatus>("POST", "/api/auth/login", { password }),
  logout: () => call<AuthStatus>("POST", "/api/auth/logout"),
  setPassword: (current: string, next: string, setupToken = "") =>
    call<AuthStatus>("PUT", "/api/auth/password", { current, new: next, setup_token: setupToken }),
  aup: () => call<AupStatus>("GET", "/api/aup"),
  acceptAup: (version: string) => call<AupStatus>("POST", "/api/aup/accept", { version, agree: true }),
  clearPassword: (current: string) => call<AuthStatus>("DELETE", "/api/auth/password", { current }),
  targetRegister: (id: string) =>
    call<{ run_id: null; view: "all"; findings: Finding[] }>("GET", `/api/targets/${id}/findings?view=all`),
  setFindingStatus: (targetId: string, fkey: string, status: FindingStatus, note: string) =>
    call<{ status: FindingStatus; note: string; updated_at: string }>(
      "PUT",
      `/api/targets/${targetId}/findings/${encodeURIComponent(fkey)}/status`,
      { status, note }
    ),
  targetCsvUrl: (id: string) => `/api/targets/${id}/findings.csv`,
  tenantCsvUrl: (id: string) => `/api/tenants/${id}/findings.csv`,
  targetReportUrl: (id: string, fmt: "md" | "html", download = true) =>
    `/api/targets/${id}/report.${fmt}${download ? "" : "?download=false"}`,
  tenantReportUrl: (id: string, fmt: "md" | "html", download = true) =>
    `/api/tenants/${id}/report.${fmt}${download ? "" : "?download=false"}`,
  traffic: (runId: string, f: { q?: string; method?: string; status?: string; scope?: string; offset?: number; limit?: number }) => {
    const params = new URLSearchParams();
    Object.entries(f).forEach(([k, v]) => {
      if (v !== undefined && v !== "") params.set(k, String(v));
    });
    return call<TrafficPage>("GET", `/api/runs/${runId}/traffic?${params}`);
  },
  trafficRequest: (runId: string, requestId: string) =>
    call<TrafficRequest>("GET", `/api/runs/${runId}/traffic/${encodeURIComponent(requestId)}`),
  findingEvidence: (targetId: string, fkey: string) =>
    call<{ fkey: string; evidence: EvidenceItem[] }>("GET", `/api/targets/${targetId}/findings/${fkey}/evidence`),
  attachTraffic: (runId: string, requestId: string, body: { fkey: string; role: EvidenceRole; note: string }) =>
    call<{ attached: boolean; fkey: string }>("POST", `/api/runs/${runId}/traffic/${encodeURIComponent(requestId)}/attach`, body),
  removeEvidence: (id: string) => call<{ removed: string }>("DELETE", `/api/evidence/${id}`),
  sources: (path: string) => call<SourceListing>("GET", `/api/sources?path=${encodeURIComponent(path)}`),
  sourceDownloadUrl: (path: string) => `/api/sources/download?path=${encodeURIComponent(path)}`,
  notifications: () => call<NotifySettings>("GET", "/api/notifications"),
  saveNotifications: (body: NotifySettingsIn) => call<NotifySettings>("PUT", "/api/notifications", body),
  testNotification: (body: { webhook_url?: string; mention?: string; public_url?: string }) =>
    call<NotifySettings & { ok: boolean }>("POST", "/api/notifications/test", body),
  getLlm: () => call<LlmSettings>("GET", "/api/settings/llm"),
  saveLlm: (body: Partial<LlmSettings> & { api_key?: string }) =>
    call<LlmSettings>("PUT", "/api/settings/llm", body),
  fetchModels: (body: { gateway_url?: string; api_key?: string; provider?: string }) =>
    call<LlmSettings>("POST", "/api/settings/llm/fetch-models", body),
  webSearch: () => call<WebSearchSettings>("GET", "/api/settings/web-search"),
  saveWebSearch: (body: WebSearchIn) => call<WebSearchSettings>("PUT", "/api/settings/web-search", body),
  guardTemplates: () => call<GuardTemplate[]>("GET", "/api/guard-templates"),
  createGuardTemplate: (body: GuardTemplateIn) => call<GuardTemplate>("POST", "/api/guard-templates", body),
  saveGuardTemplate: (id: string, body: GuardTemplateIn) => call<GuardTemplate>("PUT", `/api/guard-templates/${id}`, body),
  deleteGuardTemplate: (id: string) => call<void>("DELETE", `/api/guard-templates/${id}`),
  profiles: () => call<LlmProfiles>("GET", "/api/llm/profiles"),
  createProfile: (body: LlmProfileIn) => call<LlmSettings>("POST", "/api/llm/profiles", body),
  saveProfile: (id: string, body: LlmProfileIn) => call<LlmSettings>("PUT", `/api/llm/profiles/${id}`, body),
  deleteProfile: (id: string) => call<void>("DELETE", `/api/llm/profiles/${id}`),
  defaultProfile: (id: string) => call<LlmProfiles>("POST", `/api/llm/profiles/${id}/default`),
  fetchProfileModels: (id: string, body: { gateway_url?: string; api_key?: string; provider?: string }) =>
    call<LlmSettings>("POST", `/api/llm/profiles/${id}/fetch-models`, body),
  pingLlm: (body: Omit<LlmProfileIn, "name"> & { profile_id?: string }) => call<LlmPing>("POST", "/api/llm/ping", body),
  testTarget: (target: string, exclude: string[]) => call<TargetTest>("POST", "/api/targets/test", { target, exclude }),
  runLog: (runId: string, after = 0) => call<RunLog>("GET", `/api/runs/${runId}/log?after=${after}`),
  updateTarget: (id: string, body: TargetDraft) => call<Target>("PUT", `/api/targets/${id}`, body),
  parseInstruction: (text: string) =>
    call<{ target: TargetDraft; problems: Problem[]; given: string[] }>("POST", "/api/instructions/parse", { text }),
  tenants: () => call<Tenant[]>("GET", "/api/tenants"),
  tenant: (id: string) => call<Tenant>("GET", `/api/tenants/${id}`),
  createTenant: (body: { name: string; contact?: string | null; notes?: string | null }) =>
    call<Tenant>("POST", "/api/tenants", body),
  deleteTenant: (id: string) => call<void>("DELETE", `/api/tenants/${id}`),
  dashboard: (id: string, days = 30) => call<Dashboard>("GET", `/api/tenants/${id}/dashboard?days=${days}`),
  targets: (tenantId: string) => call<Target[]>("GET", `/api/tenants/${tenantId}/targets`),
  createTarget: (tenantId: string, body: TargetDraft) =>
    call<Target>("POST", `/api/tenants/${tenantId}/targets`, body),
  target: (id: string) => call<Target>("GET", `/api/targets/${id}`),
  /** Every run of every target, with its cached findings (for in-app alerts). */
  allRuns: () => call<(Run & { findings?: Finding[] })[]>("GET", "/api/runs"),
  deleteTarget: (id: string) => call<void>("DELETE", `/api/targets/${id}`),
  targetAssets: (id: string) => call<AssetMap>("GET", `/api/targets/${id}/assets`),
  runCoverage: (runId: string) => call<Coverage>("GET", `/api/runs/${runId}/coverage`),
  runWstg: (runId: string) => call<WstgCoverage>("GET", `/api/runs/${runId}/wstg`),
  compareRuns: (id: string) => call<{ target_id: string; runs: CompareRow[] }>("GET", `/api/targets/${id}/compare`),
  targetFindings: (id: string, runId?: string) =>
    call<{ run_id: string | null; run_status?: string; findings: Finding[] }>(
      "GET",
      `/api/targets/${id}/findings${runId ? `?run_id=${runId}` : ""}`
    ),
  finding: (runId: string, findingId: string) =>
    call<Record<string, unknown>>("GET", `/api/runs/${runId}/findings/${encodeURIComponent(findingId)}`),
  startRun: (targetId: string, budgetUsd?: number, mode: RunMode = "strix", sourceScope: SourceScope = "full") =>
    call<Run>("POST", `/api/targets/${targetId}/runs`, { mode, source_scope: sourceScope, ...(budgetUsd === undefined ? {} : { budget_usd: budgetUsd }) }),
  sourceChanges: (targetId: string) => call<SourceChanges>("GET", `/api/targets/${targetId}/source-changes`),
  board: (runId: string) => call<Board>("GET", `/api/runs/${runId}/board`),
  /** v0.9.0h: a Sentinel retests one finding after a fix; its result sets the status. */
  retestFinding: (targetId: string, fkey: string) =>
    call<Run>("POST", `/api/targets/${targetId}/findings/${encodeURIComponent(fkey)}/retest`, {}),
  verifyFinding: (runId: string, findingId: string, budgetUsd?: number) =>
    call<Run>("POST", `/api/runs/${runId}/board/findings/${findingId}/verify`, budgetUsd === undefined ? {} : { budget_usd: budgetUsd }),
  runReport: (runId: string) => call<{ markdown?: string; ready?: boolean }>("GET", `/api/runs/${runId}/data/report`),
  addBoardTask: (runId: string, body: BoardTaskIn) => call<BoardTask>("POST", `/api/runs/${runId}/board/tasks`, body),
  cancelBoardTask: (runId: string, taskId: string) => call<BoardTask>("POST", `/api/runs/${runId}/board/tasks/${taskId}/cancel`),
  queueTask: (runId: string, body: QueueTaskIn) => call<{ id: string }>("POST", `/api/runs/${runId}/queue`, body),
  cancelQueueTask: (runId: string, taskId: string) => call<BoardTask>("POST", `/api/runs/${runId}/queue/${taskId}/cancel`),
  queuePriority: (runId: string, taskId: string, priority: number) =>
    call<BoardTask>("PUT", `/api/runs/${runId}/queue/${taskId}/priority`, { priority }),
  searchBoard: (runId: string, q: string) =>
    call<BoardSearch>("GET", `/api/runs/${runId}/board/search?q=${encodeURIComponent(q)}`),
  boardArtifact: (runId: string, artifactId: string) =>
    call<BoardArtifact & { content: string; truncated: boolean }>("GET", `/api/runs/${runId}/board/artifacts/${artifactId}`),
  stopRun: (runId: string) => call<Run>("POST", `/api/runs/${runId}/stop`),
  runDeleteChallenge: (runId: string) =>
    call<{ challenge: string; question: string; confirm_name: string; expires_in: number }>("POST", `/api/runs/${runId}/delete-challenge`),
  deleteRun: (runId: string, body: { confirm_name: string; challenge: string; answer: string }) =>
    call<void>("DELETE", `/api/runs/${runId}`, body),
  pauseRun: (runId: string) => call<Run>("POST", `/api/runs/${runId}/pause`),
  resumeRun: (runId: string) => call<Run>("POST", `/api/runs/${runId}/resume`),
  targetLive: (targetId: string, runId?: string) =>
    call<Flow>("GET", `/api/targets/${targetId}/live${runId ? `?run_id=${runId}` : ""}`),
  agentEvents: (runId: string, agentId: string) =>
    call<{ agent: LiveAgent | null; events: AgentEvent[]; truncated: boolean }>(
      "GET",
      `/api/runs/${runId}/agents/${encodeURIComponent(agentId)}/events`
    ),
  steer: (runId: string, message: string, agentId?: string | null) =>
    call<Steering>("POST", `/api/runs/${runId}/steer`, { message, agent_id: agentId ?? null }),
  chat: (runId: string) => call<Chat>("GET", `/api/runs/${runId}/chat`),
  sendChat: (runId: string, message: string, agentId?: string | null) =>
    call<Steering>("POST", `/api/runs/${runId}/chat`, { message, agent_id: agentId ?? null }),
  openRequests: () => call<InputRequest[]>("GET", "/api/requests"),
  answerRequest: (runId: string, requestId: string, value: string) =>
    call<{ id: string; request_id: string; status: string; error: string | null }>(
      "POST",
      `/api/runs/${runId}/requests/${requestId}/answer`,
      { value }
    ),
  skills: () => call<SkillList>("GET", "/api/skills"),
  skill: (key: string) => call<Skill>("GET", `/api/skills/${key}`),
  toggleSkill: (key: string, enabled: boolean) =>
    call<SkillList>("PUT", `/api/skills/${key}/enabled`, { enabled }),
  addSkill: (body: SkillIn) => call<Skill>("POST", "/api/skills", body),
  deleteSkill: (key: string) => call<void>("DELETE", `/api/skills/${key}`),
  runSummary: (runId: string) =>
    call<Record<string, unknown>>("GET", `/api/runs/${runId}/data/summary`),
};

export interface SourceUpload {
  path: string;
  files: number;
}

/** Upload a ZIP or a folder's files (multipart, with progress 0..1). */
export function uploadSource(form: FormData, onProgress: (fraction: number) => void): Promise<SourceUpload> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", "/api/sources/upload");
    xhr.upload.onprogress = (e) => {
      if (e.lengthComputable) onProgress(e.loaded / e.total);
    };
    xhr.onload = () => {
      let body: { detail?: unknown } & Partial<SourceUpload> = {};
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        /* not JSON */
      }
      if (xhr.status >= 200 && xhr.status < 300) resolve(body as SourceUpload);
      else reject(new ApiError(typeof body.detail === "string" ? body.detail : `Upload failed (${xhr.status})`));
    };
    xhr.onerror = () => reject(new ApiError("Upload failed: the connection dropped."));
    xhr.send(form);
  });
}

// -- Blackboard (blackboard-mode runs, STEP 7A) ------------------------------

export type TaskStatus = "pending" | "in_progress" | "done" | "partial" | "blocked" | "cancelled";

export interface BoardTask {
  id: string;
  run_id: string;
  parent_id: string | null;
  from_handoff_id: string | null;
  role: string;
  title: string;
  objective: string;
  prerequisites: string[];
  status: TaskStatus;
  priority: number;
  turn_budget: number;
  turns_used: number;
  cost_usd: number | null;
  created_by: string;
  note: string | null;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
}

export interface BoardHandoff {
  id: string;
  task_id: string;
  status: "done" | "partial" | "blocked";
  summary: string;
  tried: string[];
  next_steps: string[];
  blocker: string | null;
  facts: string[];
  findings: string[];
  artifact_ids: string[];
  source: "worker" | "auto";
  created_at: string;
}

export interface BoardFact {
  id: string;
  task_id: string | null;
  kind: string;
  value: string;
  detail: string | null;
  artifact_id: string | null;
  seen: number;
}

export interface BoardFinding {
  id: string;
  task_id: string | null;
  title: string;
  vuln_class: string;
  endpoint: string | null;
  parameter: string | null;
  method: string | null;
  severity: Severity;
  status: string;
  summary: string | null;
  report_ref: string | null;
  artifact_id: string | null;
  seen: number;
  /** A Sentinel's answer (v0.9.0a): "" until one checked it. */
  verdict?: "" | "verified" | "unverified" | "false_positive";
  verdict_note?: string;
  verified_at?: string | null;
  verify_run_id?: string;
  /** in_run (v0.9.0c): the Sentinel works inside this mission run, not a run of its own. */
  verify_run?: { id: string; status: string; pause_reason: string; cost_usd: number | null; budget_usd: number | null; in_run?: boolean } | null;
  /** True when a Sentinel can be sent now (suspected or reported, none on it). */
  verifiable?: boolean;
}

export interface BoardArtifact {
  id: string;
  task_id: string | null;
  kind: string;
  title: string;
  path: string;
  size: number;
  created_at: string;
}

export interface Board {
  run_id: string;
  run_status: string;
  active: boolean;
  current_task_id: string | null;
  mode?: RunMode;
  counts: Record<TaskStatus, number>;
  turns_used: number;
  tasks: BoardTask[];
  handoffs: BoardHandoff[];
  facts: BoardFact[];
  findings: BoardFinding[];
  artifacts: BoardArtifact[];
  events: BoardEvent[];
  decisions: BoardDecision[];
  /** v0.9.0d: "pool" when Cortex queues tasks and Senko starts Strikers. */
  spawn_mode?: string;
  queue?: StrikerQueue;
  /** v0.9.0g: Cortex's hypothesis ledger. */
  hypotheses?: Hypothesis[];
}

/** One line of Cortex's hypothesis ledger (v0.9.0g). */
export interface Hypothesis {
  id: string;
  title: string;
  rationale: string | null;
  status: "open" | "confirmed" | "refuted" | "abandoned";
  reason: string | null;
  task_ids: string[];
  reopened: number;
  created_by: string;
  created_at: string;
  closed_at: string | null;
}

export interface ScanImport {
  kind: string;
  facts: number;
  leads: number;
}

/** Operator: put an nmap / nuclei / httpx / ffuf output file on a run's Grid (v0.9.0g). */
export async function importScan(runId: string, file: File, kind = "auto"): Promise<ScanImport> {
  const form = new FormData();
  form.append("file", file);
  form.append("kind", kind);
  const res = await fetch(`/api/runs/${runId}/board/import`, { method: "POST", body: form, cache: "no-store" });
  const data = (await res.json().catch(() => ({}))) as { detail?: unknown } & Partial<ScanImport>;
  if (!res.ok) throw new ApiError(typeof data.detail === "string" ? data.detail : `Import failed (${res.status})`);
  return data as ScanImport;
}

/** The Striker pool's task queue of a mission run (v0.9.0d). */
export interface StrikerQueue {
  counts: Record<string, number>;
  running: number;
  slots: number;
  tasks: QueueTask[];
}

export interface QueueTask {
  id: string;
  title: string;
  role: string;
  status: TaskStatus;
  ready: boolean;
  priority: number;
  prerequisites: string[];
  mutating: boolean;
  host: string;
  turn_budget: number;
  turns_used: number;
  attempts: number;
  agent_id: string;
  created_by: string;
  created_at: string;
  claimed_at: string | null;
  heartbeat_at: string | null;
  ended_at: string | null;
  note: string | null;
  relay: { status: string; summary: string } | null;
}

export interface QueueTaskIn {
  title: string;
  objective: string;
  role?: string;
  priority?: number;
  mutating?: boolean;
  host?: string;
}

export interface BoardEvent {
  id: string;
  actor: "planner" | "main" | "operator" | string;
  kind: string;
  summary: string;
  detail: Record<string, unknown>;
  cost_usd: number | null;
  created_at: string;
}

export interface BoardDecision {
  id: string;
  kind: "escalation" | "extend" | string;
  question: string;
  options: string[];
  default_option: string;
  status: "main" | "pending" | "answered" | "timeout";
  answer: string | null;
  answered_by: string | null;
  expires_at: string;
  created_at: string;
  answered_at: string | null;
}

export interface BoardTaskIn {
  title: string;
  objective: string;
  role: string;
  prerequisites?: string[];
  priority?: number;
}

export interface BoardSearch {
  logs: { id: string; task_id: string | null; kind: string; title: string; snippet: string }[];
  facts: BoardFact[];
  findings: BoardFinding[];
}

// Tool library: scripts agents saved for reuse (one library for all targets).
export interface AgentTool {
  id: string;
  name: string;
  description: string;
  language: "python" | "bash" | string;
  usage: string;
  tags: string[];
  version: number;
  based_on: string;
  enabled: boolean;
  origin_target_id: string | null;
  origin_target_name: string | null;
  origin_run_id: string | null;
  created_by: string;
  target_id: string | null;
  target_name: string | null;
  run_id: string | null;
  updated_by: string;
  uses: number;
  ok_count: number;
  fail_count: number;
  last_used_at: string | null;
  last_used_by: string | null;
  created_at: string;
  updated_at: string;
  from_this_target: boolean;
}

export interface AgentToolVersion {
  tool_id: string;
  version: number;
  description: string;
  language: string;
  target_id: string | null;
  run_id: string | null;
  saved_by: string;
  created_at: string;
  source?: string;
  usage?: string;
}

export interface AgentToolDetail extends AgentTool {
  source: string;
  versions: AgentToolVersion[];
}
