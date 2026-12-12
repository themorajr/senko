import { useCallback, useEffect, useState } from "react";
import { Plus, Save, ShieldCheck, Trash2 } from "lucide-react";
import { api, ApiError, NOISE_LEVELS, type GuardTemplate, type GuardTemplateIn, type Meta, type NoiseLevel, type Problem } from "./api";
import { Button, Card, ErrorBox, Field, cx, inputClass, toLines } from "./ui";

type Draft = { name: string; description: string; mode: string; exclude: string; notes: string; noise: NoiseLevel | "" };

const blank: Draft = { name: "", description: "", mode: "strict", exclude: "", notes: "", noise: "" };

const toDraft = (t: GuardTemplate): Draft => ({
  name: t.name,
  description: t.description,
  mode: t.mode,
  exclude: t.exclude.join("\n"),
  notes: t.notes,
  noise: t.noise ?? "",
});

const fromDraft = (d: Draft): GuardTemplateIn => ({
  name: d.name.trim(),
  description: d.description.trim(),
  mode: d.mode,
  exclude: toLines(d.exclude),
  notes: d.notes.trim(),
  noise: d.noise,
});

/** Saved guard templates (#/guard-templates): presets picked later in the target form. */
export default function GuardTemplatesPage({ meta }: { meta: Meta | null }) {
  const [items, setItems] = useState<GuardTemplate[]>([]);
  const [selected, setSelected] = useState<string | null>(null); // null = new
  const [draft, setDraft] = useState<Draft>(blank);
  const [problems, setProblems] = useState<Problem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const reload = useCallback(async (select?: string | null) => {
    const list = await api.guardTemplates();
    setItems(list);
    const found = list.find((t) => t.id === select);
    setSelected(found ? found.id : null);
    setDraft(found ? toDraft(found) : blank);
  }, []);

  useEffect(() => {
    reload().catch((e) => setError(String(e.message ?? e)));
  }, [reload]);

  const set = (patch: Partial<Draft>) => setDraft((d) => ({ ...d, ...patch }));
  const pick = (t: GuardTemplate | null) => {
    setSelected(t ? t.id : null);
    setDraft(t ? toDraft(t) : blank);
    setProblems([]);
    setError(null);
    setNotice(null);
  };

  const save = async () => {
    setBusy(true);
    setError(null);
    setNotice(null);
    setProblems([]);
    try {
      const saved = selected ? await api.saveGuardTemplate(selected, fromDraft(draft)) : await api.createGuardTemplate(fromDraft(draft));
      await reload(saved.id);
      setNotice("Template saved. Pick it under Guard template when you create or edit a target.");
    } catch (e) {
      if (e instanceof ApiError) {
        setProblems(e.problems);
        setError(e.problems.length ? null : e.message);
      } else setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    const current = items.find((t) => t.id === selected);
    if (!current || !window.confirm(`Delete guard template "${current.name}"? Targets that used it keep their settings.`)) return;
    try {
      await api.deleteGuardTemplate(current.id);
      await reload(null);
    } catch (e) {
      setError(String(e instanceof Error ? e.message : e));
    }
  };

  const mode = meta?.guard_templates.find((g) => g.id === draft.mode);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-white">Guard templates</h1>
        <p className="mt-1 text-sm text-slate-400">
          Save a scope-guard setup once (guard mode, Exclude list, rules for the agents) and apply it to new or edited targets.
          Applying copies the values into the target, so editing a template later does not change existing targets.
        </p>
      </div>

      <div className="grid gap-6 lg:grid-cols-[260px_1fr]">
        <div className="space-y-2">
          {items.map((t) => (
            <button
              key={t.id}
              onClick={() => pick(t)}
              className={cx(
                "w-full rounded-lg border px-3 py-2.5 text-left",
                selected === t.id ? "border-bolt/60 bg-bolt/10" : "border-line bg-panel hover:border-bolt/40"
              )}
            >
              <div className="flex items-center gap-1.5 text-sm font-medium text-white">
                <ShieldCheck className="h-3.5 w-3.5 text-bolt" />
                <span className="truncate">{t.name}</span>
              </div>
              <p className="truncate text-xs text-slate-500">
                {meta?.guard_templates.find((g) => g.id === t.mode)?.label ?? t.mode} · {t.exclude.length} excluded
              </p>
            </button>
          ))}
          {items.length === 0 && <p className="text-sm text-slate-500">No templates yet.</p>}
          <Button kind="ghost" onClick={() => pick(null)}>
            <Plus className="h-4 w-4" /> New template
          </Button>
        </div>

        <Card className="space-y-5">
          <div className="grid gap-5 md:grid-cols-[1fr_240px]">
            <Field label="Name" problems={problems} name="name">
              <input className={inputClass} value={draft.name} onChange={(e) => set({ name: e.target.value })} placeholder="Web app, no admin area" />
            </Field>
            <Field label="Guard mode" hint={mode?.description} problems={problems} name="mode">
              <select className={inputClass} value={draft.mode} onChange={(e) => set({ mode: e.target.value })}>
                {meta?.guard_templates.map((g) => (
                  <option key={g.id} value={g.id}>
                    {g.label}
                  </option>
                ))}
              </select>
            </Field>
          </div>
          <Field label="Description" problems={problems} name="description">
            <input className={inputClass} value={draft.description} onChange={(e) => set({ description: e.target.value })} placeholder="When to use this template" />
          </Field>
          <Field
            label="Exclude (one per line)"
            hint="URLs, paths, domains, IPs or CIDR ranges the agents must never touch. Added to the target's own Exclude list."
            problems={problems}
            name="exclude"
          >
            <textarea
              className={inputClass + " min-h-28 font-mono text-xs"}
              value={draft.exclude}
              onChange={(e) => set({ exclude: e.target.value })}
              placeholder={"https://app.example.com/logout\nhttps://app.example.com/admin/delete\nsso.example.com"}
            />
          </Field>
          <Field
            label="Rules for the agents (optional)"
            hint="Added to the target's Notes, which bind the whole team (e.g. 'No brute force', 'Max 5 requests per second')."
            problems={problems}
            name="notes"
          >
            <textarea className={inputClass + " min-h-20"} value={draft.notes} onChange={(e) => set({ notes: e.target.value })} />
          </Field>
          <Field label="Noise profile" hint="Copied into the target when the template is applied." problems={problems} name="noise">
            <select className={inputClass} value={draft.noise} onChange={(e) => set({ noise: e.target.value as NoiseLevel | "" })}>
              <option value="">Leave the target's setting</option>
              {NOISE_LEVELS.map((n) => (
                <option key={n.id} value={n.id}>
                  {n.label}
                </option>
              ))}
            </select>
          </Field>

          <ErrorBox message={error} />
          {notice && <p className="text-sm text-bolt-bright">{notice}</p>}
          <div className="flex flex-wrap gap-2">
            <Button onClick={() => void save()} disabled={busy || !draft.name.trim()}>
              <Save className="h-4 w-4" /> {busy ? "Saving…" : selected ? "Save" : "Create template"}
            </Button>
            {selected && (
              <Button kind="danger" onClick={() => void remove()}>
                <Trash2 className="h-4 w-4" /> Delete
              </Button>
            )}
          </div>
        </Card>
      </div>
    </div>
  );
}
