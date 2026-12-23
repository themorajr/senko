import { useCallback, useEffect, useRef, useState } from "react";
import { Download, Globe, KeyRound, Plug, Plus, Save, Star, Trash2 } from "lucide-react";
import {
  api,
  ApiError,
  type LlmPing,
  type LlmProfileIn,
  type LlmProfiles,
  type LlmSettings,
  type Meta,
  type WebSearchProvider,
  type WebSearchSettings,
} from "./api";
import { PingResult, errorText } from "./ConnectionTest";
import { Button, Card, Combobox, ErrorBox, Field, PageHeader, cx, inputClass, plural } from "./ui";

type Draft = LlmProfileIn & { api_key: string };

const blank: Draft = {
  name: "",
  gateway_url: "",
  provider: "openai",
  thinking_level: "high",
  default_model: "",
  provider_routing: "",
  small_model: false,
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
  small_model: p.small_model ?? false,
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
  const [base, setBase] = useState<Draft>(blank); // the draft as loaded or saved: tells unsaved edits apart
  const [busy, setBusy] = useState<"save" | "fetch" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [ping, setPing] = useState<LlmPing | null>(null);
  const [pinging, setPinging] = useState(false);
  const pingTurn = useRef(0);

  // A ping only speaks for the values it was sent with.
  useEffect(() => {
    pingTurn.current += 1;
    setPing(null);
    setPinging(false);
  }, [draft, selected]);

  // The buttons stay in view at the bottom while the outcome sits at the end of the form: bring it into view.
  const outcome = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (error || notice || pinging || ping) outcome.current?.scrollIntoView({ block: "nearest" });
  }, [error, notice, pinging, ping]);

  const current = data?.profiles.find((p) => p.id === selected) ?? null;
  const set = (patch: Partial<Draft>) => setDraft((d) => ({ ...d, ...patch }));

  const open = useCallback((id: string | null, next: Draft) => {
    setSelected(id);
    setDraft(next);
    setBase(next);
  }, []);
  const dirty = JSON.stringify(draft) !== JSON.stringify(base);
  const switchTo = (id: string | null, next: Draft) => {
    if (dirty && !window.confirm("Leave this profile without saving? Your changes will be lost.")) return;
    open(id, next);
    setNotice(null);
    setError(null);
  };

  const reload = useCallback(async (select?: string | null) => {
    const res = await api.profiles();
    setData(res);
    const id = select === undefined ? res.default_id : select;
    const found = res.profiles.find((p) => p.id === id);
    open(found ? found.id : null, found ? toDraft(found) : { ...blank, name: `Profile ${res.profiles.length + 1}` });
  }, [open]);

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
      if (id === null) {
        id = (await api.createProfile(body())).id;
        // It exists from here on: when fetching the models fails, the next click must update it, not create a second one.
        setSelected(id);
      } else await api.saveProfile(id, body());
      setBase(draft);
      setData(await api.profiles());
      if (kind === "fetch") {
        const p = await api.fetchProfileModels(id, {
          gateway_url: draft.gateway_url,
          provider: draft.provider,
          ...(draft.api_key ? { api_key: draft.api_key } : {}),
        });
        setNotice(`Loaded ${plural(p.models.length, "model")} from ${host(p.gateway_url)}.`);
      } else setNotice("Profile saved.");
      await reload(id);
    } catch (e) {
      setError(e instanceof ApiError ? e.problems.map((p) => p.message).join(" ") || e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  /** Sends "ping" with the values in the form; nothing is saved. */
  const test = async () => {
    const mine = ++pingTurn.current;
    setPinging(true);
    setPing(null);
    setError(null);
    setNotice(null);
    try {
      const { name: _name, ...rest } = body();
      const result = await api.pingLlm({ ...rest, ...(selected ? { profile_id: selected } : {}) });
      if (pingTurn.current === mine) setPing(result);
    } catch (e) {
      if (pingTurn.current === mine) setError(errorText(e));
    } finally {
      if (pingTurn.current === mine) setPinging(false);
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
    setError(null);
    try {
      await api.defaultProfile(current.id);
      setData(await api.profiles()); // only the star moves; unsaved edits in the form stay
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    }
  };

  return (
    <div className="space-y-6">
      <PageHeader
        title="LLM settings"
        meta="Save one profile per gateway (for example a local model and a cloud provider). Each target picks a profile; the starred one is the default."
      />

      <div className="grid gap-6 xl:grid-cols-[260px_minmax(0,1fr)]">
        <div className="grid content-start gap-2 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-1">
          {data?.profiles.map((p) => (
            <button
              key={p.id}
              onClick={() => p.id !== selected && switchTo(p.id, toDraft(p))}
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
                {host(p.gateway_url)} · {plural(p.models.length, "model")}
              </p>
            </button>
          ))}
          <Button
            kind="ghost"
            onClick={() => switchTo(null, { ...blank, name: `Profile ${(data?.profiles.length ?? 0) + 1}` })}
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
                  ? `${plural(current.models.length, "model")}, fetched ${new Date(current.fetched_at).toLocaleString()}. Type to filter.`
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

          <label className="flex items-start gap-3 rounded-lg border border-line bg-white/[0.02] px-3 py-2.5">
            <input
              type="checkbox"
              className="mt-1 h-4 w-4 accent-[#1fb6ff]"
              checked={!!draft.small_model}
              onChange={(e) => set({ small_model: e.target.checked })}
            />
            <span>
              <span className="block text-sm font-medium text-slate-200">Small model (small context window)</span>
              <span className="block text-xs text-slate-500">
                When an agent's context is nearly full, it renames itself "&lt;task&gt; #1", writes handover notes and asks its
                parent (Cortex in Mission runs) to start "&lt;task&gt; #2", which continues from those notes.
              </span>
            </span>
          </label>

          <div ref={outcome} className="scroll-mb-20 space-y-3 empty:hidden">
            <ErrorBox message={error} />
            {notice && <p className="text-sm text-bolt-bright">{notice}</p>}
            {pinging && (
              <p role="status" className="text-sm text-slate-400">
                Sending ping to {draft.default_model}…
              </p>
            )}
            {ping && <PingResult result={ping} />}
          </div>

          <div className="senko-actionbar flex flex-wrap gap-2">
            <Button kind="ghost" onClick={() => act("fetch")} disabled={!draft.gateway_url || busy !== null}>
              <Download className="h-4 w-4" />
              {busy === "fetch" ? "Fetching…" : "Fetch models"}
            </Button>
            <Button
              kind="ghost"
              onClick={() => void test()}
              disabled={!draft.gateway_url || !draft.default_model.trim() || pinging || busy !== null}
              title={draft.default_model.trim() ? "Sends one short message to the model with the values above. Uses a few tokens." : "Choose a default model first"}
            >
              <Plug className="h-4 w-4" />
              {pinging ? "Testing…" : "Test connection"}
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

      <WebSearchCard profiles={data} />
    </div>
  );
}

const SEARCH_LABELS: Record<WebSearchProvider, string> = {
  searxng: "SearXNG (free, built in)",
  auto: "Auto (run's OpenRouter key)",
  openrouter: "OpenRouter",
  exa: "Exa",
  perplexity: "Perplexity",
  off: "Off",
};

function WebSearchCard({ profiles }: { profiles: LlmProfiles | null }) {
  const [saved, setSaved] = useState<WebSearchSettings | null>(null);
  const [form, setForm] = useState<WebSearchSettings | null>(null);
  const [key, setKey] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    api
      .webSearch()
      .then((w) => {
        setSaved(w);
        setForm(w);
      })
      .catch((e) => setError(String(e.message ?? e)));
  }, []);

  if (!form) return null;
  const set = (patch: Partial<WebSearchSettings>) => setForm((f) => (f ? { ...f, ...patch } : f));
  const needsKey = form.provider === "exa" || form.provider === "perplexity";
  const usesOpenRouter = form.provider === "openrouter" || form.provider === "auto";
  const searx = form.provider === "searxng";
  const keySaved = saved?.api_key_set && saved.provider === form.provider;

  const save = async (clear = false) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const { api_key_set: _set, api_key_hint: _hint, searxng_default: _default, ...rest } = form;
      const next = await api.saveWebSearch({ ...rest, ...(key ? { api_key: key } : {}), api_key_clear: clear });
      setSaved(next);
      setForm(next);
      setKey("");
      setNotice("Web search saved. It applies to runs started from now on.");
    } catch (e) {
      setError(e instanceof ApiError ? e.problems.map((p) => p.message).join(" ") || e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card className="space-y-5">
      <div>
        <h2 className="flex items-center gap-2 text-lg font-semibold text-white">
          <Globe className="h-5 w-5 text-bolt" /> Web search
        </h2>
        <p className="mt-1 text-sm text-slate-400">
          The agents' web_search tool looks up CVEs, advisories and documentation. SearXNG is free: Docker runs it next to Senko
          and it asks several search engines, no API key. OpenRouter reuses an OpenRouter key (OpenRouter's web plugin, about
          $0.005-0.01 per search plus the model's tokens, counted toward the run budget on the OpenRouter route).
        </p>
      </div>

      <div className="grid gap-5 md:grid-cols-[260px_1fr_140px]">
        <Field label="Provider">
          <select className={inputClass} value={form.provider} onChange={(e) => set({ provider: e.target.value as WebSearchProvider })}>
            {(Object.keys(SEARCH_LABELS) as WebSearchProvider[]).map((p) => (
              <option key={p} value={p}>
                {SEARCH_LABELS[p]}
              </option>
            ))}
          </select>
        </Field>
        {form.provider === "openrouter" ? (
          <Field label="Key from LLM profile" hint="Used when no key is typed below. Empty = the run's own profile (if it is OpenRouter).">
            <select className={inputClass} value={form.profile_id} onChange={(e) => set({ profile_id: e.target.value })}>
              <option value="">The run's own profile</option>
              {profiles?.profiles.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name} ({p.api_style})
                </option>
              ))}
            </select>
          </Field>
        ) : searx ? (
          <Field
            label="SearXNG URL"
            hint={
              form.searxng_default
                ? `Empty = ${form.searxng_default} (the searxng service in docker compose).`
                : "No SearXNG on this server: runs fall back to the run's OpenRouter key. Start Senko with Docker, or enter a SearXNG URL."
            }
            problems={[]}
            name="searxng_url"
          >
            <input
              className={inputClass + " font-mono"}
              value={form.searxng_url}
              onChange={(e) => set({ searxng_url: e.target.value })}
              placeholder={form.searxng_default || "http://searxng:8080"}
            />
          </Field>
        ) : (
          <div className="self-center text-xs text-slate-500">
            {form.provider === "auto"
              ? "Runs whose LLM profile is OpenRouter search with that key and model. Other runs have no web search unless EXA_API_KEY or PERPLEXITY_API_KEY is set on the server."
              : form.provider === "off"
                ? "The tool tells the agents that web search is off."
                : `Needs a ${SEARCH_LABELS[form.provider]} API key.`}
          </div>
        )}
        <Field label="Results per search">
          <input
            className={inputClass}
            type="number"
            min={1}
            max={20}
            value={form.max_results}
            onChange={(e) => set({ max_results: Math.max(1, Math.min(20, Number(e.target.value) || 5)) })}
            disabled={!usesOpenRouter && !searx}
          />
        </Field>
      </div>

      {usesOpenRouter && (
        <Field
          label="Search model (optional)"
          hint="The OpenRouter model that reads the results and writes the answer. Empty = the run's model (or the picked profile's default model). A small, cheap model is enough."
        >
          <input className={inputClass + " font-mono"} value={form.model} onChange={(e) => set({ model: e.target.value })} placeholder="provider/model-id" />
        </Field>
      )}

      {(needsKey || form.provider === "openrouter") && (
        <Field
          label={needsKey ? `${SEARCH_LABELS[form.provider]} API key` : "OpenRouter API key (optional)"}
          hint={keySaved ? `A key is saved (${saved?.api_key_hint || "hidden"}). Leave empty to keep it.` : "Stored on the Senko server only; never sent back to the browser."}
        >
          <div className="relative">
            <KeyRound className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
            <input
              type="password"
              autoComplete="off"
              className={inputClass + " pl-9"}
              value={key}
              onChange={(e) => setKey(e.target.value)}
              placeholder={keySaved ? "••••••••" : "key"}
            />
          </div>
        </Field>
      )}

      <ErrorBox message={error} />
      {notice && <p className="text-sm text-bolt-bright">{notice}</p>}
      {/* Not senko-actionbar: two sticky bars on one page would lie on top of each other. */}
      <div className="flex flex-wrap gap-2">
        <Button onClick={() => void save()} disabled={busy}>
          <Save className="h-4 w-4" /> {busy ? "Saving…" : "Save web search"}
        </Button>
        {keySaved && (
          <Button kind="ghost" onClick={() => void save(true)} disabled={busy}>
            <Trash2 className="h-4 w-4" /> Remove key
          </Button>
        )}
      </div>
    </Card>
  );
}
