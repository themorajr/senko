import { useEffect, useState } from "react";
import { ArrowLeft, FileText, Rocket, TriangleAlert, Wand2 } from "lucide-react";
import { api, ApiError, type LlmSettings, type Meta, type Problem, type TargetDraft } from "./api";
import { Button, Card, ErrorBox, Field, inputClass, toLines } from "./ui";

const EXAMPLE = `Pentest the customer portal before release.

Target: https://portal.example.com

Exclude:
- https://portal.example.com/billing
- admin.example.com

Guard: domain
Run level: high
Goal:
Model:`;

export default function NewTargetPage({
  meta,
  tenantId,
  onBack,
  onCreated,
  onOpenSettings,
}: {
  meta: Meta | null;
  tenantId: string;
  onBack: () => void;
  onCreated: (targetId: string, startNow: boolean) => void;
  onOpenSettings: () => void;
}) {
  const [tenantName, setTenantName] = useState("");
  const [bulk, setBulk] = useState(false);
  const [llm, setLlm] = useState<LlmSettings | null>(null);
  const [mode, setMode] = useState<"form" | "text">("form");
  const [text, setText] = useState(EXAMPLE);
  const [name, setName] = useState("");
  const [scope, setScope] = useState("");
  const [exclude, setExclude] = useState("");
  const [guard, setGuard] = useState("strict");
  const [level, setLevel] = useState("med");
  const [goal, setGoal] = useState("");
  const [model, setModel] = useState("");
  const [notes, setNotes] = useState("");
  const [problems, setProblems] = useState<Problem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.tenant(tenantId).then((t) => setTenantName(t.name)).catch(() => undefined);
  }, [tenantId]);

  useEffect(() => {
    api
      .getLlm()
      .then((s) => {
        setLlm(s);
        setModel((m) => m || s.default_model);
      })
      .catch(() => undefined);
  }, []);

  const levelInfo = meta?.run_levels.find((l) => l.id === level);
  const guardInfo = meta?.guard_templates.find((g) => g.id === guard);

  const fill = (draft: TargetDraft) => {
    setBulk(draft.scope.length > 1);
    setScope(draft.scope.join("\n"));
    setExclude(draft.exclude.join("\n"));
    setGuard(draft.guard_template);
    setLevel(draft.run_level);
    setGoal(draft.goal ?? "");
    if (draft.model) setModel(draft.model);
    setNotes(draft.notes ?? "");
  };

  const parse = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await api.parseInstruction(text);
      fill(res.target);
      setProblems(res.problems);
      setMode("form");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const submit = async (startNow: boolean) => {
    setBusy(true);
    setError(null);
    setProblems([]);
    try {
      const target = await api.createTarget(tenantId, {
        name: name.trim(),
        bulk,
        scope: bulk ? toLines(scope) : [scope.trim()].filter(Boolean),
        exclude: toLines(exclude),
        guard_template: guard,
        run_level: level,
        goal: goal.trim() || null,
        model,
        notes: notes.trim() || null,
      });
      onCreated(target.id, startNow);
    } catch (e) {
      if (e instanceof ApiError) {
        setProblems(e.problems);
        setError(e.message);
      } else setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const noModels = !llm?.models.length;

  return (
    <div className="space-y-6">
      <button onClick={onBack} className="inline-flex items-center gap-1 text-sm text-slate-400 hover:text-white">
        <ArrowLeft className="h-4 w-4" /> {tenantName || "Tenant"}
      </button>
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold text-white">Add target</h1>
          <p className="mt-1 text-sm text-slate-400">
            One asset per target. The guard blocks anything outside the target or inside Exclude.
          </p>
        </div>
        <div className="flex rounded-lg border border-line p-0.5 text-sm">
          {(["form", "text"] as const).map((m) => (
            <button
              key={m}
              onClick={() => setMode(m)}
              className={
                "rounded-md px-3 py-1.5 " +
                (mode === m ? "bg-bolt/15 text-bolt-bright" : "text-slate-400 hover:text-white")
              }
            >
              {m === "form" ? "Form" : "Paste instruction"}
            </button>
          ))}
        </div>
      </div>

      {noModels && (
        <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 px-4 py-3 text-sm text-amber-200">
          No models loaded yet.{" "}
          <button className="underline hover:text-white" onClick={onOpenSettings}>
            Open LLM Settings
          </button>{" "}
          and press Fetch models first.
        </div>
      )}

      {mode === "text" ? (
        <Card className="space-y-4">
          <Field
            label="Instruction"
            hint="Use the headings Target, Exclude, Guard, Run level, Goal and Model. Senko splits and checks them."
          >
            <textarea
              className={inputClass + " min-h-[320px] font-mono"}
              value={text}
              onChange={(e) => setText(e.target.value)}
            />
          </Field>
          <ErrorBox message={error} />
          <Button onClick={parse} disabled={busy}>
            <Wand2 className="h-4 w-4" /> Check and fill the form
          </Button>
        </Card>
      ) : (
        <Card className="space-y-5">
          <div className="grid gap-5 md:grid-cols-2">
            <div className="space-y-2">
              <Field
                label={bulk ? "Targets (bulk)" : "Target"}
                hint={bulk ? "One per line: URL, domain, IP or CIDR range." : "A URL, domain or IP address."}
                problems={problems}
                name="scope"
              >
                {bulk ? (
                  <textarea
                    className={inputClass + " min-h-[120px] font-mono"}
                    value={scope}
                    onChange={(e) => setScope(e.target.value)}
                    placeholder={"https://app.example.com\napi.example.com\n10.0.0.0/24"}
                  />
                ) : (
                  <input
                    className={inputClass + " font-mono"}
                    value={scope.split("\n")[0]}
                    onChange={(e) => setScope(e.target.value)}
                    placeholder="https://app.example.com"
                  />
                )}
              </Field>
              <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-400">
                <input
                  type="checkbox"
                  className="h-3.5 w-3.5 accent-[#1fb6ff]"
                  checked={bulk}
                  onChange={(e) => {
                    setBulk(e.target.checked);
                    if (!e.target.checked) setScope(toLines(scope)[0] ?? "");
                  }}
                />
                Bulk
              </label>
              {bulk && (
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
                value={exclude}
                onChange={(e) => setExclude(e.target.value)}
                placeholder={"admin.example.com\nhttps://app.example.com/billing"}
              />
            </Field>
          </div>

          <Field label="Display name" hint="Optional. Defaults to the target itself." problems={problems} name="name">
            <input className={inputClass} value={name} onChange={(e) => setName(e.target.value)} placeholder="Customer portal" />
          </Field>

          <div className="grid gap-5 md:grid-cols-2">
            <Field label="Guard template" hint={guardInfo?.description} problems={problems} name="guard_template">
              <select className={inputClass} value={guard} onChange={(e) => setGuard(e.target.value)}>
                {meta?.guard_templates.map((g) => (
                  <option key={g.id} value={g.id}>
                    {g.label}
                  </option>
                ))}
              </select>
            </Field>
            <Field
              label="Run level"
              hint={levelInfo ? (levelInfo.needs_goal ? "Runs until the goal is met or you press Stop." : `${levelInfo.max_turns} turns per agent.`) : undefined}
              problems={problems}
              name="run_level"
            >
              <select className={inputClass} value={level} onChange={(e) => setLevel(e.target.value)}>
                {meta?.run_levels.map((l) => (
                  <option key={l.id} value={l.id}>
                    {l.label}
                    {l.needs_goal ? "" : ` · ${l.max_turns} runs`}
                  </option>
                ))}
              </select>
            </Field>
          </div>

          {levelInfo?.needs_goal && (
            <Field label="Goal" hint="What counts as done, e.g. 'Gain admin access to the portal'." problems={problems} name="goal">
              <input className={inputClass} value={goal} onChange={(e) => setGoal(e.target.value)} />
            </Field>
          )}

          <Field label="Model" problems={problems} name="model">
            <select className={inputClass} value={model} onChange={(e) => setModel(e.target.value)} disabled={noModels}>
              {noModels && <option value="">No models loaded</option>}
              {llm?.models.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </Field>

          <Field label="Notes for the agents" hint="Credentials, focus areas, rules of engagement.">
            <textarea className={inputClass + " min-h-[80px]"} value={notes} onChange={(e) => setNotes(e.target.value)} />
          </Field>

          <ErrorBox message={error} />

          <div className="flex flex-wrap gap-2">
            <Button kind="ghost" onClick={() => submit(false)} disabled={busy}>
              <FileText className="h-4 w-4" /> Add target
            </Button>
            <Button onClick={() => submit(true)} disabled={busy || noModels}>
              <Rocket className="h-4 w-4" /> Add and start run
            </Button>
          </div>
        </Card>
      )}
    </div>
  );
}
