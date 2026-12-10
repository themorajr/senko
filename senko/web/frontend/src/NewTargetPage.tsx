import { useEffect, useState } from "react";
import { ArrowLeft, FileText, Rocket, Wand2 } from "lucide-react";
import { api, ApiError, type LlmProfiles, type Meta, type Problem } from "./api";
import { TargetFields, draftFrom, emptyForm, formFrom, profileOf, type TargetForm } from "./TargetForm";
import { Button, Card, ErrorBox, Field, inputClass } from "./ui";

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
        const next = formFrom(res.target, false);
        return { ...next, name: f.name, profileId: f.profileId, model: res.target.model || f.model, auth: f.auth };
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

          <div className="flex flex-wrap gap-2">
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
