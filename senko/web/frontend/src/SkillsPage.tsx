import { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, BookOpen, Eye, Lock, Plus, Search, Trash2, Upload, X } from "lucide-react";
import { api, ApiError, type Problem, type Skill, type SkillList } from "./api";
import { Button, Card, Combobox, ErrorBox, Field, cx, inputClass } from "./ui";

type Filter = "all" | "enabled" | "disabled" | "custom";

const FILTERS: { id: Filter; label: string }[] = [
  { id: "all", label: "All" },
  { id: "enabled", label: "Enabled" },
  { id: "disabled", label: "Disabled" },
  { id: "custom", label: "Custom" },
];

const INTERNAL = new Set(["scan_modes", "coordination", "analysis"]);
const NAME_RE = /^[a-z0-9][a-z0-9_]{1,63}$/;

function GlobalWarning({ running }: { running: number }) {
  return (
    <div className="flex gap-3 rounded-xl border border-amber-400/40 bg-amber-400/5 px-4 py-3 text-sm text-amber-100">
      <AlertTriangle className="mt-0.5 h-5 w-5 shrink-0 text-amber-300" />
      <div className="space-y-1">
        <p className="font-semibold text-amber-200">Skills are global: every change applies to the whole engine.</p>
        <p className="text-amber-100/80">
          Turning a skill on or off, or adding or deleting a custom skill, changes <b>every new run of every tenant and
          target</b>. Runs already in progress keep the skills they started with
          {running > 0 && (
            <>
              {" "}
              (<b>{running}</b> running now)
            </>
          )}
          .
        </p>
        <p className="text-amber-100/80">
          A custom skill is placed in the agents' instructions as is. Only add text you wrote or trust, and only
          third-party skills whose license allows it.
        </p>
      </div>
    </div>
  );
}

function Toggle({ on, disabled, onChange }: { on: boolean; disabled?: boolean; onChange: (on: boolean) => void }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      disabled={disabled}
      onClick={() => onChange(!on)}
      className={cx(
        "relative h-5 w-9 shrink-0 rounded-full border transition-colors disabled:cursor-not-allowed disabled:opacity-50",
        on ? "border-bolt bg-bolt/70" : "border-line bg-ink"
      )}
    >
      <span
        className={cx(
          "absolute top-0.5 h-3.5 w-3.5 rounded-full bg-white transition-all",
          on ? "left-[18px]" : "left-0.5"
        )}
      />
    </button>
  );
}

function SkillViewer({ skillKey, onClose }: { skillKey: string; onClose: () => void }) {
  const [skill, setSkill] = useState<Skill | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api.skill(skillKey).then(setSkill).catch((e: Error) => setError(e.message));
  }, [skillKey]);
  return (
    <div className="fixed inset-0 z-40 flex justify-end bg-black/60" onClick={onClose}>
      <div
        className="flex h-full w-full max-w-3xl flex-col border-l border-line bg-panel"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start gap-3 border-b border-line px-5 py-4">
          <div className="min-w-0 flex-1">
            <p className="font-mono text-xs text-slate-500">{skillKey}</p>
            <h2 className="truncate text-lg font-semibold text-white">{skill?.title ?? "…"}</h2>
            {skill?.description && <p className="mt-1 text-sm text-slate-400">{skill.description}</p>}
          </div>
          <button onClick={onClose} className="text-slate-400 hover:text-white" aria-label="Close">
            <X className="h-5 w-5" />
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-auto p-5">
          <ErrorBox message={error} />
          {skill?.content !== undefined && (
            <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-relaxed text-slate-300">
              {skill.content}
            </pre>
          )}
        </div>
      </div>
    </div>
  );
}

type Draft = { category: string; name: string; description: string; content: string };
const blank: Draft = { category: "custom", name: "", description: "", content: "" };

function frontmatterDescription(text: string): string {
  const m = /^---\s*\n([\s\S]*?)\n---\s*\n/.exec(text);
  if (!m) return "";
  const line = m[1].split("\n").find((l) => /^description\s*:/.test(l));
  return line ? line.replace(/^description\s*:\s*/, "").replace(/^["']|["']$/g, "").trim() : "";
}

function AddSkill({
  categories,
  existing,
  onSaved,
  onCancel,
}: {
  categories: string[];
  existing: Set<string>;
  onSaved: (skill: Skill) => void;
  onCancel: () => void;
}) {
  const [draft, setDraft] = useState<Draft>(blank);
  const [ack, setAck] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [problems, setProblems] = useState<Problem[]>([]);
  const set = (patch: Partial<Draft>) => setDraft((d) => ({ ...d, ...patch }));
  const key = `${draft.category}/${draft.name}`;
  const replacing = existing.has(key);

  const loadFile = async (file: File | undefined) => {
    if (!file) return;
    if (file.size > 200_000) {
      setError("The file is larger than 200 KB.");
      return;
    }
    const text = await file.text();
    const stem = file.name
      .replace(/\.(md|markdown|txt)$/i, "")
      .toLowerCase()
      .replace(/[^a-z0-9_]+/g, "_")
      .replace(/^_+|_+$/g, "");
    setError(null);
    set({ content: text, name: draft.name || stem, description: draft.description || frontmatterDescription(text) });
  };

  const save = async () => {
    setBusy(true);
    setError(null);
    setProblems([]);
    try {
      const saved = await api.addSkill({ ...draft, replace: replacing });
      onSaved(saved);
    } catch (e) {
      if (e instanceof ApiError) setProblems(e.problems);
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const nameProblem = draft.name && !NAME_RE.test(draft.name) ? "Use 2-64 lowercase letters, digits or _." : null;

  return (
    <Card className="space-y-4 border-bolt/40">
      <div className="flex items-center gap-2">
        <Plus className="h-4 w-4 text-bolt" />
        <h2 className="font-semibold text-white">Add a custom skill</h2>
        <button onClick={onCancel} className="ml-auto text-slate-400 hover:text-white" aria-label="Cancel">
          <X className="h-4 w-4" />
        </button>
      </div>
      <p className="text-sm text-slate-400">
        A skill is a Markdown playbook (techniques, payloads, how to confirm a finding). Upload a <code>.md</code> file
        or paste the text. Agents see its name and description and load it when it fits their task.
      </p>
      <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-dashed border-line px-4 py-3 text-sm text-slate-300 hover:border-bolt">
        <Upload className="h-4 w-4 text-bolt" />
        Choose a .md file
        <input
          type="file"
          accept=".md,.markdown,.txt,text/markdown,text/plain"
          className="hidden"
          onChange={(e) => void loadFile(e.target.files?.[0])}
        />
      </label>
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Category" name="category" problems={problems} hint="Existing folder or a new one, e.g. custom">
          <Combobox value={draft.category} options={categories} onChange={(v) => set({ category: v.trim().toLowerCase() })} />
        </Field>
        <Field
          label="Name"
          name="name"
          problems={problems}
          hint={nameProblem ?? "Lowercase letters, digits and _, e.g. thai_bank_api"}
        >
          <input className={inputClass} value={draft.name} onChange={(e) => set({ name: e.target.value })} />
        </Field>
      </div>
      <Field label="Description" name="description" problems={problems} hint="When should an agent use this skill?">
        <input
          className={inputClass}
          maxLength={500}
          value={draft.description}
          onChange={(e) => set({ description: e.target.value })}
        />
      </Field>
      <Field label="Content (Markdown)" name="content" problems={problems}>
        <textarea
          className={cx(inputClass, "h-64 font-mono text-xs")}
          value={draft.content}
          onChange={(e) => set({ content: e.target.value })}
          placeholder={"---\nname: My skill\ndescription: When to use it\n---\n\n# Techniques\n..."}
        />
      </Field>
      {replacing && (
        <p className="text-sm text-amber-300">A custom skill named {key} exists. Saving replaces it.</p>
      )}
      <label className="flex items-start gap-2 rounded-lg border border-amber-400/30 bg-amber-400/5 px-3 py-2 text-sm text-amber-100">
        <input type="checkbox" className="mt-0.5" checked={ack} onChange={(e) => setAck(e.target.checked)} />
        <span>
          I understand this skill becomes available to <b>every new run of every tenant and target</b>, and that I may
          use its content (my own work, or a license that allows it).
        </span>
      </label>
      <ErrorBox message={error} />
      <div className="flex gap-2">
        <Button
          onClick={save}
          disabled={busy || !ack || !draft.name || !draft.content.trim() || !!nameProblem}
        >
          <Upload className="h-4 w-4" />
          {replacing ? "Replace skill" : "Add skill"}
        </Button>
        <Button kind="ghost" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </Card>
  );
}

export default function SkillsPage() {
  const [data, setData] = useState<SkillList | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [showInternal, setShowInternal] = useState(false);
  const [viewing, setViewing] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);

  const reload = useCallback(() => {
    api
      .skills()
      .then(setData)
      .catch((e: Error) => setError(e.message));
  }, []);
  useEffect(reload, [reload]);

  const toggle = async (skill: Skill, on: boolean) => {
    setBusyKey(skill.key);
    setError(null);
    try {
      setData(await api.toggleSkill(skill.key, on));
      setNotice(`${skill.key} ${on ? "enabled" : "disabled"} for all new runs.`);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyKey(null);
    }
  };

  const remove = async (skill: Skill) => {
    if (!window.confirm(`Delete custom skill ${skill.key}? New runs of every tenant will no longer have it.`)) return;
    setBusyKey(skill.key);
    try {
      await api.deleteSkill(skill.key);
      setNotice(`${skill.key} deleted.`);
      reload();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusyKey(null);
    }
  };

  const skills = data?.skills ?? [];
  const categories = useMemo(
    () => Array.from(new Set(["custom", ...skills.map((s) => s.category)])).filter((c) => !INTERNAL.has(c)).sort(),
    [skills]
  );
  const customKeys = useMemo(() => new Set(skills.filter((s) => s.source === "custom").map((s) => s.key)), [skills]);

  const groups = useMemo(() => {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    const shown = skills.filter((s) => {
      if (s.internal && !showInternal) return false;
      if (filter === "enabled" && !s.enabled) return false;
      if (filter === "disabled" && s.enabled) return false;
      if (filter === "custom" && s.source !== "custom") return false;
      const hay = `${s.key} ${s.title} ${s.description}`.toLowerCase();
      return words.every((w) => hay.includes(w));
    });
    const byCat = new Map<string, Skill[]>();
    for (const s of shown) byCat.set(s.category, [...(byCat.get(s.category) ?? []), s]);
    return Array.from(byCat.entries()).sort(([a], [b]) => a.localeCompare(b));
  }, [skills, query, filter, showInternal]);

  const total = skills.filter((s) => !s.internal).length;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-0 flex-1">
          <h1 className="flex items-center gap-2 text-2xl font-semibold text-white">
            <BookOpen className="h-6 w-6 text-bolt" /> Skills
          </h1>
          <p className="mt-1 text-sm text-slate-400">
            Playbooks the agents load for a vulnerability class, technology or tool.{" "}
            {data && (
              <>
                {total} skills · {data.custom_count} custom · {data.disabled_count} disabled
              </>
            )}
          </p>
        </div>
        {!adding && (
          <Button onClick={() => setAdding(true)}>
            <Plus className="h-4 w-4" /> Add skill
          </Button>
        )}
      </div>

      <GlobalWarning running={data?.running_runs ?? 0} />

      {adding && (
        <AddSkill
          categories={categories}
          existing={customKeys}
          onCancel={() => setAdding(false)}
          onSaved={(s) => {
            setAdding(false);
            setNotice(`${s.key} saved. Every new run can now use it.`);
            reload();
          }}
        />
      )}

      <ErrorBox message={error} />
      {notice && (
        <div className="rounded-lg border border-bolt/30 bg-bolt/5 px-3 py-2 text-sm text-bolt-bright">{notice}</div>
      )}

      <div className="flex flex-wrap items-center gap-3">
        <div className="relative min-w-[220px] flex-1">
          <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
          <input
            className={cx(inputClass, "pl-9")}
            placeholder="Search skills"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </div>
        <div className="flex rounded-lg border border-line p-0.5">
          {FILTERS.map((f) => (
            <button
              key={f.id}
              onClick={() => setFilter(f.id)}
              className={cx(
                "rounded-md px-3 py-1.5 text-xs font-medium",
                filter === f.id ? "bg-bolt/15 text-bolt-bright" : "text-slate-400 hover:text-white"
              )}
            >
              {f.label}
            </button>
          ))}
        </div>
        <label className="flex items-center gap-2 text-xs text-slate-400">
          <input type="checkbox" checked={showInternal} onChange={(e) => setShowInternal(e.target.checked)} />
          Show engine internals
        </label>
      </div>

      {data && groups.length === 0 && <p className="text-sm text-slate-500">No skills match.</p>}

      {groups.map(([category, items]) => (
        <Card key={category} className="p-0">
          <div className="flex items-center gap-2 border-b border-line px-5 py-3">
            <h2 className="font-mono text-sm font-semibold text-bolt-bright">{category}</h2>
            <span className="text-xs text-slate-500">{items.length}</span>
          </div>
          <ul className="divide-y divide-line">
            {items.map((s) => (
              <li key={s.key} className={cx("flex items-start gap-4 px-5 py-3", !s.enabled && "opacity-60")}>
                <Toggle
                  on={s.enabled}
                  disabled={s.locked || busyKey === s.key}
                  onChange={(on) => void toggle(s, on)}
                />
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium text-white">{s.name}</span>
                    {s.source === "custom" && (
                      <span className="rounded-full border border-bolt/40 px-2 py-0.5 text-[10px] uppercase text-bolt-bright">
                        custom
                      </span>
                    )}
                    {s.locked && (
                      <span
                        className="inline-flex items-center gap-1 rounded-full border border-line px-2 py-0.5 text-[10px] uppercase text-slate-400"
                        title="Every agent loads this skill; it cannot be disabled."
                      >
                        <Lock className="h-3 w-3" /> core
                      </span>
                    )}
                  </div>
                  {s.description && <p className="mt-0.5 line-clamp-2 text-sm text-slate-400">{s.description}</p>}
                </div>
                <div className="flex shrink-0 gap-1">
                  <button
                    onClick={() => setViewing(s.key)}
                    className="rounded-md p-1.5 text-slate-400 hover:bg-white/5 hover:text-white"
                    title="View"
                    aria-label={`View ${s.key}`}
                  >
                    <Eye className="h-4 w-4" />
                  </button>
                  {s.source === "custom" && (
                    <button
                      onClick={() => void remove(s)}
                      disabled={busyKey === s.key}
                      className="rounded-md p-1.5 text-slate-400 hover:bg-red-500/10 hover:text-red-300"
                      title="Delete"
                      aria-label={`Delete ${s.key}`}
                    >
                      <Trash2 className="h-4 w-4" />
                    </button>
                  )}
                </div>
              </li>
            ))}
          </ul>
        </Card>
      ))}

      {viewing && <SkillViewer skillKey={viewing} onClose={() => setViewing(null)} />}
    </div>
  );
}
