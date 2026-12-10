import { TriangleAlert } from "lucide-react";
import type { LlmProfiles, LlmSettings, Meta, Problem, TargetDraft } from "./api";
import { Combobox, Field, inputClass, toLines } from "./ui";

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
};

/** "" / 0 / invalid -> 0 (unlimited). */
export function parseBudget(text: string): number {
  const n = Number(text.trim().replace(/^[$]/, ""));
  return Number.isFinite(n) && n > 0 ? Math.round(n * 100) / 100 : 0;
}

export function formatUsd(value: number | null | undefined): string {
  if (value === null || value === undefined) return "–";
  if (value === 0) return "$0";
  return value < 0.01 ? `$${value.toFixed(4)}` : `$${value.toFixed(2)}`;
}

export function formFrom(draft: TargetDraft, keepName = true): TargetForm {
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
  };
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
    budget_usd: parseBudget(f.budget),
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
  problems,
}: {
  form: TargetForm;
  set: (patch: Partial<TargetForm>) => void;
  meta: Meta | null;
  profiles: LlmProfiles | null;
  problems: Problem[];
}) {
  const levelInfo = meta?.run_levels.find((l) => l.id === form.level);
  const guardInfo = meta?.guard_templates.find((g) => g.id === form.guard);
  const profile = profileOf(profiles, form.profileId);
  const defaultName = profileOf(profiles, "")?.name;

  return (
    <div className="space-y-5">
      <div className="grid gap-5 md:grid-cols-2">
        <div className="space-y-2">
          <Field
            label={form.bulk ? "Targets (bulk)" : "Target"}
            hint={form.bulk ? "One per line: URL, domain, IP or CIDR range." : "A URL, domain or IP address."}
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

      <Field label="Display name" hint="Optional. Defaults to the target itself." problems={problems} name="name">
        <input className={inputClass} value={form.name} onChange={(e) => set({ name: e.target.value })} placeholder="Customer portal" />
      </Field>

      <div className="grid gap-5 md:grid-cols-[1fr_1fr_200px]">
        <Field label="Guard template" hint={guardInfo?.description} problems={problems} name="guard_template">
          <select className={inputClass} value={form.guard} onChange={(e) => set({ guard: e.target.value })}>
            {meta?.guard_templates.map((g) => (
              <option key={g.id} value={g.id}>
                {g.label}
              </option>
            ))}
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
                {l.needs_goal ? "" : ` · ${l.max_turns} runs`}
              </option>
            ))}
          </select>
        </Field>
        <Field
          label="Budget (USD)"
          hint={parseBudget(form.budget) ? "The run winds down and stops at this LLM spend." : "Empty or 0 = unlimited."}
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
      </div>

      {levelInfo?.needs_goal && (
        <Field label="Goal" hint="What counts as done, e.g. 'Gain admin access to the portal'." problems={problems} name="goal">
          <input className={inputClass} value={form.goal} onChange={(e) => set({ goal: e.target.value })} />
        </Field>
      )}

      <div className="grid gap-5 md:grid-cols-[240px_1fr]">
        <Field label="LLM profile" problems={problems} name="llm_profile_id">
          <select
            className={inputClass}
            value={form.profileId}
            onChange={(e) => {
              const next = profileOf(profiles, e.target.value);
              const keep = next?.models.includes(form.model);
              set({ profileId: e.target.value, model: keep ? form.model : next?.default_model ?? "" });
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

      <Field label="Notes for the agents" hint="Credentials, focus areas, rules of engagement.">
        <textarea className={inputClass + " min-h-[80px]"} value={form.notes} onChange={(e) => set({ notes: e.target.value })} />
      </Field>
    </div>
  );
}
