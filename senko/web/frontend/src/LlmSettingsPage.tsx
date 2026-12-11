import { useCallback, useEffect, useState } from "react";
import { Download, KeyRound, Plus, Save, Star, Trash2 } from "lucide-react";
import { api, ApiError, type LlmProfileIn, type LlmProfiles, type LlmSettings, type Meta } from "./api";
import { Button, Card, Combobox, ErrorBox, Field, cx, inputClass } from "./ui";

type Draft = LlmProfileIn & { api_key: string };

const blank: Draft = {
  name: "",
  gateway_url: "",
  provider: "openai",
  thinking_level: "high",
  default_model: "",
  provider_routing: "",
  api_key: "",
};

const STYLE_LABELS: Record<string, string> = {
  openai: "OpenAI-compatible",
  openrouter: "OpenRouter",
  anthropic: "Anthropic",
};

const isOpenRouter = (d: Draft) =>
  d.provider === "openrouter" || (d.provider === "openai" && /(^|\.)openrouter\.ai$/i.test(host(d.gateway_url)));

const toDraft = (p: LlmSettings): Draft => ({
  name: p.name,
  gateway_url: p.gateway_url,
  provider: p.provider,
  thinking_level: p.thinking_level,
  default_model: p.default_model,
  provider_routing: p.provider_routing ?? "",
  api_key: "",
});

function host(url: string) {
  try {
    return new URL(url).host;
  } catch {
    return url || "no gateway";
  }
}

export default function LlmSettingsPage({ meta }: { meta: Meta | null }) {
  const [data, setData] = useState<LlmProfiles | null>(null);
  const [selected, setSelected] = useState<string | null>(null); // null = new profile
  const [draft, setDraft] = useState<Draft>(blank);
  const [busy, setBusy] = useState<"save" | "fetch" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const current = data?.profiles.find((p) => p.id === selected) ?? null;
  const set = (patch: Partial<Draft>) => setDraft((d) => ({ ...d, ...patch }));

  const reload = useCallback(async (select?: string | null) => {
    const res = await api.profiles();
    setData(res);
    const id = select === undefined ? res.default_id : select;
    const found = res.profiles.find((p) => p.id === id);
    setSelected(found ? found.id : null);
    setDraft(found ? toDraft(found) : { ...blank, name: `Profile ${res.profiles.length + 1}` });
  }, []);

  useEffect(() => {
    reload().catch((e) => setError(String(e.message ?? e)));
  }, [reload]);

  const body = (): LlmProfileIn => {
    const { api_key, ...rest } = draft;
    return { ...rest, name: rest.name.trim() || "Profile", ...(api_key ? { api_key } : {}) };
  };

  const act = async (kind: "save" | "fetch") => {
    setBusy(kind);
    setError(null);
    setNotice(null);
    try {
      let id = selected;
      if (id === null) id = (await api.createProfile(body())).id;
      else await api.saveProfile(id, body());
      if (kind === "fetch") {
        const p = await api.fetchProfileModels(id, {
          gateway_url: draft.gateway_url,
          provider: draft.provider,
          ...(draft.api_key ? { api_key: draft.api_key } : {}),
        });
        setNotice(`Loaded ${p.models.length} models from ${host(p.gateway_url)}.`);
      } else setNotice("Profile saved.");
      await reload(id);
    } catch (e) {
      setError(e instanceof ApiError ? e.problems.map((p) => p.message).join(" ") || e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const remove = async () => {
    if (!current || !window.confirm(`Delete LLM profile "${current.name}"? Targets using it switch to the default.`)) return;
    try {
      await api.deleteProfile(current.id);
      await reload();
    } catch (e) {
      setError(e instanceof ApiError ? e.problems.map((p) => p.message).join(" ") || e.message : String(e));
    }
  };

  const makeDefault = async () => {
    if (!current) return;
    await api.defaultProfile(current.id).catch((e) => setError(String(e.message ?? e)));
    await reload(current.id);
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-white">LLM Settings</h1>
        <p className="mt-1 text-sm text-slate-400">
          Save one profile per gateway (e.g. a local model and a cloud provider). Each target picks a profile; the starred
          one is the default.
        </p>
      </div>

      <div className="grid gap-6 lg:grid-cols-[260px_1fr]">
        <div className="space-y-2">
          {data?.profiles.map((p) => (
            <button
              key={p.id}
              onClick={() => {
                setSelected(p.id);
                setDraft(toDraft(p));
                setNotice(null);
                setError(null);
              }}
              className={cx(
                "w-full rounded-lg border px-3 py-2.5 text-left",
                selected === p.id ? "border-bolt/60 bg-bolt/10" : "border-line bg-panel hover:border-bolt/40"
              )}
            >
              <div className="flex items-center gap-1.5 text-sm font-medium text-white">
                {p.id === data.default_id && <Star className="h-3.5 w-3.5 fill-bolt text-bolt" />}
                <span className="truncate">{p.name}</span>
              </div>
              <p className="truncate text-xs text-slate-500">
                {host(p.gateway_url)} · {p.models.length} models
              </p>
            </button>
          ))}
          <Button
            kind="ghost"
            onClick={() => {
              setSelected(null);
              setDraft({ ...blank, name: `Profile ${(data?.profiles.length ?? 0) + 1}` });
              setNotice(null);
              setError(null);
            }}
          >
            <Plus className="h-4 w-4" /> New profile
          </Button>
        </div>

        <Card className="space-y-5">
          <div className="grid gap-5 md:grid-cols-[1fr_1fr_200px]">
            <Field label="Profile name">
              <input className={inputClass} value={draft.name} onChange={(e) => set({ name: e.target.value })} placeholder="Local gateway" />
            </Field>
            <Field label="Gateway URL" hint="OpenAI-compatible base URL, e.g. https://openrouter.ai/api/v1 or http://litellm:4000/v1">
              <input
                className={inputClass}
                value={draft.gateway_url}
                onChange={(e) => set({ gateway_url: e.target.value })}
                placeholder="https://gateway.example.com/v1"
              />
            </Field>
            <Field label="API style">
              <select className={inputClass} value={draft.provider} onChange={(e) => set({ provider: e.target.value })}>
                {(meta?.providers ?? ["openai", "openrouter", "anthropic"]).map((p) => (
                  <option key={p} value={p}>
                    {STYLE_LABELS[p] ?? p}
                  </option>
                ))}
              </select>
            </Field>
          </div>

          <Field
            label="API key"
            hint={
              current?.api_key_set
                ? `A key is saved (${current.api_key_hint || "hidden"}). Leave empty to keep it; type it again if you change the gateway URL.`
                : "Stored on the Senko server only. It is never sent back to the browser."
            }
          >
            <div className="relative">
              <KeyRound className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
              <input
                type="password"
                autoComplete="off"
                className={inputClass + " pl-9"}
                value={draft.api_key}
                onChange={(e) => set({ api_key: e.target.value })}
                placeholder={current?.api_key_set ? "••••••••" : "sk-..."}
              />
            </div>
          </Field>

          <div className="grid gap-5 md:grid-cols-[200px_1fr]">
            <Field
              label="Thinking level"
              hint={
                isOpenRouter(draft)
                  ? "Sent to OpenRouter as reasoning.effort."
                  : "Reasoning effort for models that support it."
              }
            >
              <select className={inputClass} value={draft.thinking_level} onChange={(e) => set({ thinking_level: e.target.value })}>
                {(meta?.thinking_levels ?? []).map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>
            </Field>
            <Field
              label="Default model"
              hint={
                current?.fetched_at
                  ? `${current.models.length} models, fetched ${new Date(current.fetched_at).toLocaleString()}. Type to filter.`
                  : "Press Fetch models to load the list, or type a model id."
              }
            >
              <Combobox value={draft.default_model} options={current?.models ?? []} onChange={(m) => set({ default_model: m })} />
            </Field>
          </div>

          <Field
            label="Provider routing"
            hint={
              isOpenRouter(draft)
                ? "OpenRouter provider slugs, comma separated, e.g. google-vertex/global. Only these serve the requests, with no fallback, so the prompt cache keeps hitting. Empty = automatic routing."
                : "Optional. Sent as provider.only (no fallbacks) for OpenRouter-style gateways. Empty = not sent."
            }
          >
            <input
              className={inputClass}
              value={draft.provider_routing}
              onChange={(e) => set({ provider_routing: e.target.value })}
              placeholder="google-vertex/global"
            />
          </Field>

          <ErrorBox message={error} />
          {notice && <p className="text-sm text-bolt-bright">{notice}</p>}

          <div className="flex flex-wrap gap-2">
            <Button kind="ghost" onClick={() => act("fetch")} disabled={!draft.gateway_url || busy !== null}>
              <Download className="h-4 w-4" />
              {busy === "fetch" ? "Fetching…" : "Fetch models"}
            </Button>
            <Button onClick={() => act("save")} disabled={busy !== null}>
              <Save className="h-4 w-4" />
              {busy === "save" ? "Saving…" : selected ? "Save" : "Create profile"}
            </Button>
            {current && current.id !== data?.default_id && (
              <Button kind="ghost" onClick={makeDefault}>
                <Star className="h-4 w-4" /> Make default
              </Button>
            )}
            {current && (data?.profiles.length ?? 0) > 1 && (
              <Button kind="danger" onClick={remove}>
                <Trash2 className="h-4 w-4" /> Delete
              </Button>
            )}
          </div>
        </Card>
      </div>
    </div>
  );
}
