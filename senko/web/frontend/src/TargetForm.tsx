import { useEffect, useState } from "react";
import { Code2, FolderOpen, KeyRound, Target, TriangleAlert } from "lucide-react";
import { api, NOISE_LEVELS, type NoiseLevel, type AuthPublic, type AuthSecret, type GuardTemplate, type LlmProfiles, type LlmSettings, type Meta, type OtpMode, type Problem, type TargetDraft } from "./api";
import { TargetConnection } from "./ConnectionTest";
import { SourcePicker } from "./SourcePicker";
import { TERMS, roleStyle } from "./roles";
import { Button, Combobox, Field, cx, inputClass, toLines } from "./ui";

export interface TargetForm {
  name: string;
  scope: string;
  exclude: string;
  bulk: boolean;
  guard: string;
  level: string;
  goal: string;
  model: string;
  notes: string;
  profileId: string; // "" = the default profile
  budget: string; // USD, "" or 0 = unlimited
  whitebox: boolean;
  sourceDir: string; // relative to the server's sources folder
  sourceReadOnly: boolean;
  workers: string; // mission runs: workers at once (1-8)
  spawnMode: "pool" | "cortex"; // v0.9.0d: who starts Strikers in a mission
  strikerTurns: string;
  strikerMinutes: string;
  noise: NoiseLevel; // v0.9.0f
  fallbacks: string[]; // v0.9.0h: backup LLM profile ids, in order
  windowStart: string; // "" = any time
  windowEnd: string;
  windowTz: string;
  auth: AuthForm;
}

/** Target Authentication. Secret fields start empty: the server never sends them back. */
export interface AuthForm {
  enabled: boolean;
  loginUrl: string;
  instructions: string;
  username: string;
  otpMode: OtpMode;
  password: string;
  cookies: string;
  headers: string;
  totpSecret: string;
  saved: Record<AuthSecret, boolean>; // which secrets the server already holds
  clear: AuthSecret[];
}

export const emptyAuth: AuthForm = {
  enabled: false,
  loginUrl: "",
  instructions: "",
  username: "",
  otpMode: "none",
  password: "",
  cookies: "",
  headers: "",
  totpSecret: "",
  saved: { password: false, cookies: false, headers: false, totp_secret: false },
  clear: [],
};

export function authFormFrom(auth?: AuthPublic | null): AuthForm {
  if (!auth) return emptyAuth;
  return {
    ...emptyAuth,
    enabled: auth.enabled,
    loginUrl: auth.login_url,
    instructions: auth.instructions,
    username: auth.username,
    otpMode: auth.otp_mode,
    saved: {
      password: auth.password_set,
      cookies: auth.cookies_set,
      headers: auth.headers_set,
      totp_secret: auth.totp_secret_set,
    },
  };
}

export const emptyForm: TargetForm = {
  name: "",
  scope: "",
  exclude: "",
  bulk: false,
  guard: "strict",
  level: "med",
  goal: "",
  model: "",
  notes: "",
  profileId: "",
  budget: "",
  auth: emptyAuth,
  whitebox: false,
  sourceDir: "",
  sourceReadOnly: true,
  workers: "3",
  spawnMode: "pool",
  strikerTurns: "60",
  strikerMinutes: "20",
  noise: "balanced",
  fallbacks: [],
  windowStart: "",
  windowEnd: "",
  windowTz: localZone(),
};

export const BUDGET_HELP = "Write the budget as a number in USD, for example 5, 12.50 or 1,000. Use 0 for unlimited.";

/** "" or 0 -> 0 (unlimited). Null when the text is not an amount: the caller must say so
 *  and never fall back to 0, because that would lift the limit. */
export function parseBudget(text: string): number | null {
  let t = text.trim().replace(/^[$]\s*/, "");
  if (!t) return 0;
  if (/^\d{1,3}(,\d{3})+(\.\d*)?$/.test(t)) t = t.replace(/,/g, "");
  if (!/^(\d+\.?\d*|\.\d+)$/.test(t)) return null;
  const n = Math.round(Number(t) * 100) / 100;
  return n === 0 && Number(t) > 0 ? null : n; // less than a cent would round to "unlimited"
}

/** What the browser can already tell is wrong, in the same shape the server reports. */
export function formProblems(f: TargetForm): Problem[] {
  const out: Problem[] = [];
  if (parseBudget(f.budget) === null) out.push({ field: "budget_usd", message: BUDGET_HELP });
  if (!f.windowStart !== !f.windowEnd)
    out.push({ field: "test_window", message: `Set the ${f.windowStart ? "end" : "start"} time too, or press Clear to allow any time.` });
  return out;
}

export function formatUsd(value: number | null | undefined): string {
  if (value === null || value === undefined) return "–";
  if (value === 0) return "$0";
  return value < 0.01 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`;
}

function localZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

export function formFrom(draft: Omit<TargetDraft, "auth">, keepName = true, auth?: AuthPublic | null): TargetForm {
  return {
    name: keepName ? draft.name : "",
    scope: draft.scope.join("\n"),
    exclude: draft.exclude.join("\n"),
    bulk: draft.bulk || draft.scope.length > 1,
    guard: draft.guard_template,
    level: draft.run_level,
    goal: draft.goal ?? "",
    model: draft.model,
    notes: draft.notes ?? "",
    profileId: draft.llm_profile_id ?? "",
    budget: draft.budget_usd ? String(draft.budget_usd) : "",
    auth: authFormFrom(auth),
    whitebox: !!draft.whitebox,
    sourceDir: draft.source_dir ?? "",
    sourceReadOnly: draft.source_read_only ?? true,
    workers: String(draft.max_workers ?? 3),
    spawnMode: draft.spawn_mode === "cortex" ? "cortex" : "pool",
    strikerTurns: String(draft.striker_turns ?? 60),
    strikerMinutes: String(draft.striker_minutes ?? 20),
    noise: draft.noise ?? "balanced",
    fallbacks: draft.llm_fallbacks ?? [],
    windowStart: draft.test_window?.start ?? "",
    windowEnd: draft.test_window?.end ?? "",
    windowTz: draft.test_window?.tz || localZone(),
  };
}

const SECRETS: [AuthSecret, keyof AuthForm][] = [
  ["password", "password"],
  ["cookies", "cookies"],
  ["headers", "headers"],
  ["totp_secret", "totpSecret"],
];

function authPayload(a: AuthForm): Pick<TargetDraft, "auth" | "auth_clear"> {
  if (!a.enabled) {
    // Switched off: forget everything, secrets included.
    return {
      auth: { login_url: "", instructions: "", username: "", otp_mode: "none" },
      auth_clear: SECRETS.map(([k]) => k),
    };
  }
  const auth: NonNullable<TargetDraft["auth"]> = {
    login_url: a.loginUrl.trim(),
    instructions: a.instructions.trim(),
    username: a.username.trim(),
    otp_mode: a.otpMode,
  };
  for (const [key, field] of SECRETS) {
    const value = String(a[field]).trim();
    if (value) (auth as unknown as Record<string, string>)[key] = value; // empty = keep stored
  }
  return { auth, auth_clear: a.clear };
}

export function draftFrom(f: TargetForm): TargetDraft {
  return {
    name: f.name.trim(),
    bulk: f.bulk,
    scope: f.bulk ? toLines(f.scope) : [f.scope.trim()].filter(Boolean),
    exclude: toLines(f.exclude),
    guard_template: f.guard,
    run_level: f.level,
    goal: f.goal.trim() || null,
    model: f.model,
    notes: f.notes.trim() || null,
    llm_profile_id: f.profileId || null,
    budget_usd: parseBudget(f.budget) ?? 0, // formProblems() stops a budget that is not a number
    ...authPayload(f.auth),
    whitebox: f.whitebox,
    source_dir: f.sourceDir.trim(),
    source_read_only: f.sourceReadOnly,
    max_workers: Math.min(8, Math.max(1, Math.round(Number(f.workers)) || 3)),
    spawn_mode: f.spawnMode,
    striker_turns: Math.min(300, Math.max(10, Math.round(Number(f.strikerTurns)) || 60)),
    striker_minutes: Math.min(120, Math.max(3, Math.round(Number(f.strikerMinutes)) || 20)),
    noise: f.noise,
    llm_fallbacks: f.fallbacks,
    test_window: f.windowStart && f.windowEnd ? { start: f.windowStart, end: f.windowEnd, tz: f.windowTz.trim() || "UTC" } : null,
  };
}

export function profileOf(profiles: LlmProfiles | null, id: string): LlmSettings | undefined {
  return profiles?.profiles.find((p) => p.id === (id || profiles.default_id));
}

export function TargetFields({
  form,
  set,
  meta,
  profiles,
  problems: saved,
  tenantId,
}: {
  tenantId?: string;
  form: TargetForm;
  set: (patch: Partial<TargetForm>) => void;
  meta: Meta | null;
  profiles: LlmProfiles | null;
  problems: Problem[];
}) {
  // The browser's own checks show while typing; the server's come after a save.
  const own = formProblems(form);
  const problems = [...own, ...saved.filter((p) => !own.some((o) => o.field === p.field))];
  const levelInfo = meta?.run_levels.find((l) => l.id === form.level);
  const guardInfo = meta?.guard_templates.find((g) => g.id === form.guard);
  const profile = profileOf(profiles, form.profileId);
  const defaultName = profileOf(profiles, "")?.name;
  const [guardTemplates, setGuardTemplates] = useState<GuardTemplate[]>([]);
  const [applied, setApplied] = useState<string | null>(null);

  useEffect(() => {
    api.guardTemplates().then(setGuardTemplates).catch(() => undefined);
  }, []);

  // A saved guard template: set the mode, add its exclusions and rules (copied).
  const applyGuard = (id: string) => {
    const t = guardTemplates.find((g) => g.id === id);
    if (!t) return;
    const exclude = [...toLines(form.exclude)];
    for (const item of t.exclude) if (!exclude.includes(item)) exclude.push(item);
    const notes = t.notes && !form.notes.includes(t.notes) ? [form.notes.trim(), t.notes].filter(Boolean).join("\n\n") : form.notes;
    set({ guard: t.mode, exclude: exclude.join("\n"), notes, ...(t.noise ? { noise: t.noise } : {}) });
    setApplied(t.name);
  };

  return (
    <div className="space-y-5">
      <WhiteboxFields form={form} set={set} meta={meta} problems={problems} tenantId={tenantId} />

      <div className="grid gap-5 md:grid-cols-2">
        <div className="space-y-2">
          <Field
            label={form.bulk ? "Targets (bulk)" : "Target"}
            hint={
              form.whitebox && !form.scope.trim()
                ? "Optional with Whitebox. Leave empty to scan the source code only (no live testing)."
                : form.bulk
                  ? "One per line: URL, domain, IP or CIDR range."
                  : "A URL, domain or IP address."
            }
            problems={problems}
            name="scope"
          >
            {form.bulk ? (
              <textarea
                className={inputClass + " min-h-[120px] font-mono"}
                value={form.scope}
                onChange={(e) => set({ scope: e.target.value })}
                placeholder={"https://app.example.com\napi.example.com\n10.0.0.0/24"}
              />
            ) : (
              <input
                className={inputClass + " font-mono"}
                value={form.scope.split("\n")[0]}
                onChange={(e) => set({ scope: e.target.value })}
                placeholder="https://app.example.com"
              />
            )}
          </Field>
          <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-400">
            <input
              type="checkbox"
              className="h-3.5 w-3.5 accent-[#1fb6ff]"
              checked={form.bulk}
              onChange={(e) =>
                set(e.target.checked ? { bulk: true } : { bulk: false, scope: toLines(form.scope)[0] ?? "" })
              }
            />
            Bulk
          </label>
          {form.bulk && (
            <div className="flex gap-2 rounded-lg border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-xs text-amber-200">
              <TriangleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>
                Not recommended. All these assets share one run and one budget, so each gets less attention and the
                findings are harder to track. Prefer one target per asset.
              </span>
            </div>
          )}
          <TargetConnection targets={form.bulk ? [...new Set(toLines(form.scope))] : [form.scope.trim()].filter(Boolean)} exclude={toLines(form.exclude)} />
        </div>
        <Field label="Exclude" hint="Never touched. A URL with a path excludes that path." problems={problems} name="exclude">
          <textarea
            className={inputClass + " min-h-[120px] font-mono"}
            value={form.exclude}
            onChange={(e) => set({ exclude: e.target.value })}
            placeholder={"admin.example.com\nhttps://app.example.com/billing"}
          />
        </Field>
      </div>

      <Field
        label="Display name"
        hint={form.whitebox && !form.scope.trim() ? "Optional. Defaults to the folder name." : "Optional. Defaults to the target itself."}
        problems={problems}
        name="name"
      >
        <input className={inputClass} value={form.name} onChange={(e) => set({ name: e.target.value })} placeholder="Customer portal" />
      </Field>

      {/* Columns follow the room this block has: it also sits in the narrow Edit target drawer. */}
      <div className="@container">
      <div className="grid gap-5 sm:grid-cols-2 @4xl:grid-cols-[1fr_1fr_170px_150px]">
        <Field label="Guard template" hint={applied ? `Applied "${applied}". ${guardInfo?.description ?? ""}` : guardInfo?.description} problems={problems} name="guard_template">
          <select
            className={inputClass}
            value={form.guard}
            onChange={(e) => {
              if (e.target.value.startsWith("saved:")) applyGuard(e.target.value.slice(6));
              else {
                set({ guard: e.target.value });
                setApplied(null);
              }
            }}
          >
            <optgroup label="Guard mode">
              {meta?.guard_templates.map((g) => (
                <option key={g.id} value={g.id}>
                  {g.label}
                </option>
              ))}
            </optgroup>
            {guardTemplates.length > 0 && (
              <optgroup label="Saved templates (apply)">
                {guardTemplates.map((t) => (
                  <option key={t.id} value={`saved:${t.id}`}>
                    {t.name}
                  </option>
                ))}
              </optgroup>
            )}
          </select>
        </Field>
        <Field
          label="Run level"
          hint={
            levelInfo
              ? levelInfo.needs_goal
                ? "Runs until the goal is met or you press Stop."
                : `${levelInfo.max_turns} turns per agent.`
              : undefined
          }
          problems={problems}
          name="run_level"
        >
          <select className={inputClass} value={form.level} onChange={(e) => set({ level: e.target.value })}>
            {meta?.run_levels.map((l) => (
              <option key={l.id} value={l.id}>
                {l.label}
                {l.needs_goal ? "" : ` · ${l.max_turns} turns`}
              </option>
            ))}
          </select>
        </Field>
        <Field
          label="Budget (USD)"
          hint={parseBudget(form.budget) ? "At 90% the run pauses and asks you whether to add budget." : "Empty or 0 = unlimited."}
          problems={problems}
          name="budget_usd"
        >
          <div className="relative">
            <span className="pointer-events-none absolute left-3 top-2 text-sm text-slate-500">$</span>
            <input
              className={inputClass + " pl-7 font-mono"}
              inputMode="decimal"
              value={form.budget}
              onChange={(e) => set({ budget: e.target.value })}
              placeholder="0"
            />
          </div>
        </Field>
        <Field
          label={`${TERMS.strikers} at once`}
          hint={`Mission runs: how many ${TERMS.strikers} ${roleStyle("planner").label} may run at the same time (1-8).`}
          problems={problems}
          name="max_workers"
        >
          <select className={inputClass} value={form.workers} onChange={(e) => set({ workers: e.target.value })}>
            {[1, 2, 3, 4, 5, 6, 7, 8].map((n) => (
              <option key={n} value={String(n)}>
                {n}
                {n === 3 ? " (default)" : ""}
              </option>
            ))}
          </select>
        </Field>
        <Field
          label={`Who starts ${TERMS.strikers}`}
          hint={
            form.spawnMode === "pool"
              ? `${roleStyle("planner").label} queues tasks on the ${TERMS.grid}; Senko starts a ${roleStyle("worker").label} as soon as a slot is free.`
              : `${roleStyle("planner").label} starts each ${roleStyle("worker").label} itself (the mode before v0.9.0d).`
          }
          problems={problems}
          name="spawn_mode"
        >
          <select
            className={inputClass}
            value={form.spawnMode}
            onChange={(e) => set({ spawnMode: e.target.value === "cortex" ? "cortex" : "pool" })}
          >
            <option value="pool">{TERMS.strikers} pool: task queue (default)</option>
            <option value="cortex">{roleStyle("planner").label} spawns (classic)</option>
          </select>
        </Field>
        {form.spawnMode === "pool" && (
          <Field
            label={`Cap per ${roleStyle("worker").label}`}
            hint="One task each. Near the cap it wraps up and writes its Relay; past it, it is stopped."
            problems={problems}
            name="striker_turns"
          >
            <div className="flex items-center gap-2">
              <input
                className={inputClass + " w-24 font-mono"}
                inputMode="numeric"
                value={form.strikerTurns}
                onChange={(e) => set({ strikerTurns: e.target.value })}
                aria-label="Turns per Striker"
              />
              <span className="text-sm text-slate-400">turns</span>
              <input
                className={inputClass + " w-24 font-mono"}
                inputMode="numeric"
                value={form.strikerMinutes}
                onChange={(e) => set({ strikerMinutes: e.target.value })}
                aria-label="Minutes per Striker"
              />
              <span className="text-sm text-slate-400">minutes</span>
            </div>
          </Field>
        )}
        <Field label="Noise profile" hint={NOISE_LEVELS.find((n) => n.id === form.noise)?.hint} problems={problems} name="noise">
          <select className={inputClass} value={form.noise} onChange={(e) => set({ noise: e.target.value as NoiseLevel })}>
            {NOISE_LEVELS.map((n) => (
              <option key={n.id} value={n.id}>
                {n.label}
              </option>
            ))}
          </select>
        </Field>
      </div>
      </div>

      {levelInfo?.needs_goal && (
        <div
          className={cx(
            "rounded-xl border p-4 shadow-[0_0_24px_rgba(31,182,255,0.12)]",
            form.goal.trim() ? "border-bolt/50 bg-bolt/5" : "border-amber-400/60 bg-amber-400/5"
          )}
        >
          <Field
            label={
              <span className="inline-flex items-center gap-2">
                <Target className="h-4 w-4 text-bolt" /> Goal <span className="text-amber-300">* required for X-High</span>
              </span>
            }
            hint="The run keeps going until this is reached (or the budget ends / you press Stop). Be concrete, e.g. 'Gain admin access to the portal'."
            problems={problems}
            name="goal"
          >
            <input
              required
              aria-required="true"
              className={inputClass + " text-base"}
              value={form.goal}
              onChange={(e) => set({ goal: e.target.value })}
              placeholder="Gain admin access to the portal"
            />
          </Field>
        </div>
      )}

      <div className="grid gap-5 md:grid-cols-[240px_1fr]">
        <Field label="LLM profile" problems={problems} name="llm_profile_id">
          <select
            className={inputClass}
            value={form.profileId}
            onChange={(e) => {
              // Always follow the picked profile: its default model, else keep the current
              // model only when that profile serves it too.
              const next = profileOf(profiles, e.target.value);
              const keep = next?.models.includes(form.model) ? form.model : "";
              set({ profileId: e.target.value, model: next?.default_model || keep });
            }}
          >
            <option value="">Default{defaultName ? ` (${defaultName})` : ""}</option>
            {profiles?.profiles.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </Field>
        <Field
          label="Model"
          hint={profile?.models.length ? `${profile.models.length} models from ${profile.name}. Type to filter.` : "No models loaded for this profile."}
          problems={problems}
          name="model"
        >
          <Combobox value={form.model} options={profile?.models ?? []} onChange={(model) => set({ model })} />
        </Field>
      </div>

      <Field
        label="Backup LLM profiles"
        hint="Tried in order when the main profile runs out of credit, its key stops working or it keeps failing. The run's model is used if the backup serves it, else the backup's default model."
        problems={problems}
        name="llm_fallbacks"
      >
        <div className="flex flex-wrap items-center gap-2">
          {form.fallbacks.map((id, i) => (
            <span key={id} className="inline-flex items-center gap-1 rounded-lg border border-line bg-black/30 px-2 py-1 text-xs text-slate-200">
              {i + 1}. {profileOf(profiles, id)?.name ?? id}
              <button type="button" className="text-slate-500 hover:text-white" onClick={() => set({ fallbacks: form.fallbacks.filter((x) => x !== id) })}>
                ×
              </button>
            </span>
          ))}
          {form.fallbacks.length < 3 && (
            <select
              className={cx(inputClass, "w-auto")}
              value=""
              onChange={(e) => e.target.value && set({ fallbacks: [...form.fallbacks, e.target.value] })}
            >
              <option value="">Add a backup…</option>
              {profiles?.profiles
                .filter((p) => p.id !== (form.profileId || profiles.default_id) && !form.fallbacks.includes(p.id))
                .map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
            </select>
          )}
        </div>
      </Field>

      <AuthFields auth={form.auth} set={(patch) => set({ auth: { ...form.auth, ...patch } })} problems={problems} />

      <Field
        label="Test window"
        hint={
          form.windowStart && form.windowEnd
            ? "Runs only test inside this window: Senko pauses the run when it closes and resumes it when it opens. An end before the start crosses midnight."
            : "Optional. Empty = any time. For example 23:00 to 03:00."
        }
        problems={problems}
        name="test_window"
      >
        <div className="flex flex-wrap items-center gap-2">
          <input type="time" className={inputClass + " !w-32"} value={form.windowStart} onChange={(e) => set({ windowStart: e.target.value })} aria-label="Window start" />
          <span className="text-sm text-slate-500">to</span>
          <input type="time" className={inputClass + " !w-32"} value={form.windowEnd} onChange={(e) => set({ windowEnd: e.target.value })} aria-label="Window end" />
          <input className={inputClass + " !w-56 font-mono"} value={form.windowTz} onChange={(e) => set({ windowTz: e.target.value })} placeholder="Asia/Bangkok" aria-label="Time zone" />
          {(form.windowStart || form.windowEnd) && (
            <Button kind="ghost" type="button" onClick={() => set({ windowStart: "", windowEnd: "" })}>
              Clear
            </Button>
          )}
        </div>
      </Field>

      <Field label="Notes for the agents" hint="Focus areas, rules of engagement. Put logins under Authentication.">
        <textarea className={inputClass + " min-h-[80px]"} value={form.notes} onChange={(e) => set({ notes: e.target.value })} />
      </Field>
    </div>
  );
}

const OTP_MODES: { id: OtpMode; label: string; hint: string }[] = [
  { id: "none", label: "No 2FA", hint: "The login has no second factor." },
  {
    id: "totp",
    label: "Authenticator (TOTP secret)",
    hint: "The agent makes codes itself from the secret. The secret is never shown to the AI model.",
  },
  {
    id: "operator",
    label: "Ask me (SMS / e-mail OTP)",
    hint: "The agent pauses and Senko pops up a box with a countdown so you can type the code.",
  },
];

function SecretInput({
  label,
  name,
  secret,
  auth,
  set,
  problems,
  multiline,
  placeholder,
  hint,
}: {
  label: string;
  name: keyof AuthForm;
  secret: AuthSecret;
  auth: AuthForm;
  set: (patch: Partial<AuthForm>) => void;
  problems: Problem[];
  multiline?: boolean;
  placeholder?: string;
  hint?: string;
}) {
  const saved = auth.saved[secret];
  const clearing = auth.clear.includes(secret);
  const value = String(auth[name]);
  const shown = saved && !clearing ? "Saved, hidden. Type to replace, leave empty to keep." : placeholder;
  return (
    <div className="space-y-1">
      <Field label={label} hint={hint} problems={problems} name={`auth.${secret}`}>
        {multiline ? (
          <textarea
            className={inputClass + " min-h-[72px] font-mono text-xs"}
            value={value}
            onChange={(e) => set({ [name]: e.target.value, clear: auth.clear.filter((c) => c !== secret) })}
            placeholder={shown}
            autoComplete="off"
            spellCheck={false}
          />
        ) : (
          <input
            type="password"
            className={inputClass + " font-mono"}
            value={value}
            onChange={(e) => set({ [name]: e.target.value, clear: auth.clear.filter((c) => c !== secret) })}
            placeholder={shown}
            autoComplete="new-password"
          />
        )}
      </Field>
      {saved && (
        <button
          type="button"
          className={cx("text-[11px]", clearing ? "text-amber-300" : "text-slate-500 hover:text-red-300")}
          onClick={() =>
            set({
              clear: clearing ? auth.clear.filter((c) => c !== secret) : [...auth.clear, secret],
              [name]: "",
            })
          }
        >
          {clearing ? "Will be removed on save (undo)" : "Remove saved value"}
        </button>
      )}
    </div>
  );
}

export function AuthFields({
  auth,
  set,
  problems,
}: {
  auth: AuthForm;
  set: (patch: Partial<AuthForm>) => void;
  problems: Problem[];
}) {
  const mode = OTP_MODES.find((m) => m.id === auth.otpMode) ?? OTP_MODES[0];
  return (
    <div className="rounded-xl border border-line bg-black/30">
      <label className="flex cursor-pointer items-center gap-3 px-4 py-3">
        <input
          type="checkbox"
          className="h-4 w-4 accent-[#1fb6ff]"
          checked={auth.enabled}
          onChange={(e) => set({ enabled: e.target.checked })}
        />
        <KeyRound className="h-4 w-4 text-bolt" />
        <span className="text-sm font-medium text-slate-200">Authentication</span>
        <span className="text-xs text-slate-500">Let the agents log in with a test account</span>
      </label>
      {auth.enabled && (
        <div className="space-y-4 border-t border-line px-4 py-4">
          <div className="grid gap-4 md:grid-cols-[1fr_1fr_1fr]">
            <Field label="Login page" problems={problems} name="auth.login_url">
              <input
                className={inputClass + " font-mono"}
                value={auth.loginUrl}
                onChange={(e) => set({ loginUrl: e.target.value })}
                placeholder="https://app.example.com/login"
              />
            </Field>
            <Field label="Test username" problems={problems} name="auth.username">
              <input
                className={inputClass}
                value={auth.username}
                onChange={(e) => set({ username: e.target.value })}
                autoComplete="off"
                placeholder="pentest01@example.com"
              />
            </Field>
            <SecretInput label="Test password" name="password" secret="password" auth={auth} set={set} problems={problems} />
          </div>
          <Field
            label="Login steps"
            hint="Anything the agent must know before logging in, e.g. 'Pick tenant ACME first, then Sign in with e-mail'."
            problems={problems}
            name="auth.instructions"
          >
            <textarea
              className={inputClass + " min-h-[64px]"}
              value={auth.instructions}
              onChange={(e) => set({ instructions: e.target.value })}
            />
          </Field>
          <div className="grid gap-4 md:grid-cols-2">
            <SecretInput
              label="Cookies (optional)"
              name="cookies"
              secret="cookies"
              auth={auth}
              set={set}
              problems={problems}
              multiline
              placeholder="session=abc123; csrftoken=xyz"
              hint="An already logged-in session, as name=value pairs."
            />
            <SecretInput
              label="Headers (optional)"
              name="headers"
              secret="headers"
              auth={auth}
              set={set}
              problems={problems}
              multiline
              placeholder={"Authorization: Bearer eyJ...\nX-Api-Key: 123"}
              hint="One per line. Sent on every request to the target."
            />
          </div>
          <div className="grid gap-4 md:grid-cols-[1fr_1fr]">
            <Field label="Two-factor (OTP)" hint={mode.hint} problems={problems} name="auth.otp_mode">
              <select className={inputClass} value={auth.otpMode} onChange={(e) => set({ otpMode: e.target.value as OtpMode })}>
                {OTP_MODES.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.label}
                  </option>
                ))}
              </select>
            </Field>
            {auth.otpMode === "totp" && (
              <SecretInput
                label="TOTP secret"
                name="totpSecret"
                secret="totp_secret"
                auth={auth}
                set={set}
                problems={problems}
                placeholder="JBSWY3DPEHPK3PXP..."
                hint="The base32 key behind the authenticator QR code."
              />
            )}
          </div>
          <p className="text-[11px] text-slate-500">
            Secrets are write-only: after you save, Senko never sends them back to the browser, and masks them in run logs.
            Use a dedicated test account.
          </p>
        </div>
      )}
    </div>
  );
}

function WhiteboxFields({
  form,
  set,
  meta,
  problems,
  tenantId,
}: {
  tenantId?: string;
  form: TargetForm;
  set: (patch: Partial<TargetForm>) => void;
  meta: Meta | null;
  problems: Problem[];
}) {
  const [browsing, setBrowsing] = useState(false);
  const root = meta?.sources?.label;
  return (
    <div className="rounded-lg border border-line bg-black/20 p-4">
      <label className="inline-flex cursor-pointer items-center gap-2 text-sm text-slate-200">
        <input
          type="checkbox"
          className="h-4 w-4 accent-[#1fb6ff]"
          checked={form.whitebox}
          onChange={(e) => set({ whitebox: e.target.checked })}
        />
        <Code2 className="h-4 w-4 text-bolt" />
        Whitebox [Source-Code Scanning]
        <span className="text-xs text-slate-500">scan the source code, with or without a live URL</span>
      </label>
      {form.whitebox && (
        <div className="mt-4 space-y-3">
          <Field
            label="Source-code folder"
            hint={
              root
                ? `A folder inside ${root}, or upload one with Browse. With a Target URL the agents also confirm issues against it; without one they scan the code only.`
                : undefined
            }
            problems={problems}
            name="source_dir"
          >
            <div className="flex gap-2">
              <input
                className={inputClass + " font-mono"}
                value={form.sourceDir}
                onChange={(e) => set({ sourceDir: e.target.value })}
                placeholder="my-app"
              />
              <Button kind="ghost" onClick={() => setBrowsing(true)}>
                <FolderOpen className="h-4 w-4" /> Browse
              </Button>
            </div>
          </Field>
          {meta?.sources && !meta.sources.exists && (
            <div className="flex gap-2 rounded-lg border border-amber-500/30 bg-amber-500/5 px-3 py-2 text-xs text-amber-200">
              <TriangleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
              <span>
                The sources folder {meta.sources.label} is not there. With Docker, set SENKO_SOURCES in .env to the
                folder that holds your code and run docker compose up -d again.
              </span>
            </div>
          )}
          <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-400">
            <input
              type="checkbox"
              className="h-3.5 w-3.5 accent-[#1fb6ff]"
              checked={form.sourceReadOnly}
              onChange={(e) => set({ sourceReadOnly: e.target.checked })}
            />
            Read-only (recommended): agents can read the code but not change it
          </label>
        </div>
      )}
      {browsing && (
        <SourcePicker
          initial={form.sourceDir}
          tenantId={tenantId}
          onClose={() => setBrowsing(false)}
          onPick={(sourceDir) => {
            set({ sourceDir });
            setBrowsing(false);
          }}
        />
      )}
    </div>
  );
}
