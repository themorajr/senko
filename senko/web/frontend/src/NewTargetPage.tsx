import { useEffect, useState } from "react";
import { FileText, Rocket, Scale, Wand2 } from "lucide-react";
import { api, ApiError, type LlmProfiles, type Meta, type Problem } from "./api";
import { TargetFields, draftFrom, emptyForm, formFrom, formProblems, profileOf, type TargetForm } from "./TargetForm";
import { Button, Card, ErrorBox, Field, PageHeader, inputClass } from "./ui";
import { AUP_URL } from "./Aup";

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
  const [profiles, setProfiles] = useState<LlmProfiles | null>(null);
  const [mode, setMode] = useState<"form" | "text">("form");
  const [text, setText] = useState(EXAMPLE);
  const [form, setForm] = useState<TargetForm>(emptyForm);
  const [problems, setProblems] = useState<Problem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const set = (patch: Partial<TargetForm>) => setForm((f) => ({ ...f, ...patch }));

  useEffect(() => {
    api.tenant(tenantId).then((t) => setTenantName(t.name)).catch(() => undefined);
  }, [tenantId]);

  useEffect(() => {
    api
      .profiles()
      .then((p) => {
        setProfiles(p);
        setForm((f) => ({ ...f, model: f.model || profileOf(p, f.profileId)?.default_model || "" }));
      })
      .catch(() => undefined);
  }, []);

  const parse = async () => {
    setBusy(true);
    setError(null);
    try {
      const res = await api.parseInstruction(text);
      setForm((f) => {
        // Take over only what the text says; everything else in the form stays as it was.
        const next = formFrom(res.target, false);
        const given = new Set(res.given);
        return {
          ...f,
          ...(given.has("scope") && { scope: next.scope, bulk: next.bulk }),
          ...(given.has("exclude") && { exclude: next.exclude }),
          ...(given.has("guard_template") && { guard: next.guard }),
          ...(given.has("run_level") && { level: next.level }),
          ...(given.has("goal") && { goal: next.goal }),
          ...(given.has("model") && { model: next.model }),
          ...(given.has("budget_usd") && { budget: next.budget }),
          ...(given.has("notes") && { notes: next.notes }),
        };
      });
      setProblems(res.problems);
      setMode("form");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const submit = async (startNow: boolean) => {
    if (formProblems(form).length) {
      setError("Fix the fields marked in red first.");
      return;
    }
    setBusy(true);
    setError(null);
    setProblems([]);
    try {
      const target = await api.createTarget(tenantId, draftFrom(form));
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

  const noModels = profiles !== null && !profileOf(profiles, form.profileId)?.models.length;

  return (
    <div className="space-y-6">
      <PageHeader
        back={{ label: tenantName || "Tenant", onClick: onBack }}
        title="Add target"
        meta="One asset per target. The guard blocks anything outside the target or inside Exclude."
        actions={
        <div className="flex rounded-lg border border-line-strong bg-raise/60 p-0.5 font-display text-sm">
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
        }
      />

      {noModels && (
        <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 px-4 py-3 text-sm text-amber-200">
          No models loaded for this LLM profile yet.{" "}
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
          <TargetFields form={form} set={set} meta={meta} profiles={profiles} problems={problems} tenantId={tenantId} />

          <ErrorBox message={error} />

          <p className="flex items-start gap-2 text-xs leading-relaxed text-slate-500">
            <Scale className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-500" aria-hidden />
            <span>
              Add only targets you own or have written permission to test, and keep the scope within that permission. You are responsible for every run
              under the{" "}
              <a href={AUP_URL} target="_blank" rel="noreferrer" className="text-slate-400 underline decoration-slate-600 underline-offset-2 hover:text-bolt-bright">
                Acceptable Use Policy
              </a>
              .
            </span>
          </p>

          <div className="senko-actionbar flex flex-wrap gap-2">
            <Button kind="ghost" onClick={() => submit(false)} disabled={busy}>
              <FileText className="h-4 w-4" /> Add target
            </Button>
            <Button onClick={() => submit(true)} disabled={busy || !form.model}>
              <Rocket className="h-4 w-4" /> Add and start run
            </Button>
          </div>
        </Card>
      )}
    </div>
  );
}
