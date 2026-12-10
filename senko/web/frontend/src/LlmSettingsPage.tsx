import { useEffect, useState } from "react";
import { Download, KeyRound, Save } from "lucide-react";
import { api, ApiError, type LlmSettings, type Meta } from "./api";
import { Button, Card, ErrorBox, Field, inputClass } from "./ui";

export default function LlmSettingsPage({ meta }: { meta: Meta | null }) {
  const [settings, setSettings] = useState<LlmSettings | null>(null);
  const [gateway, setGateway] = useState("");
  const [provider, setProvider] = useState("openai");
  const [apiKey, setApiKey] = useState("");
  const [thinking, setThinking] = useState("high");
  const [model, setModel] = useState("");
  const [busy, setBusy] = useState<"save" | "fetch" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const apply = (s: LlmSettings) => {
    setSettings(s);
    setGateway(s.gateway_url);
    setProvider(s.provider);
    setThinking(s.thinking_level);
    setModel(s.default_model);
    setApiKey("");
  };

  useEffect(() => {
    api.getLlm().then(apply).catch((e) => setError(String(e.message ?? e)));
  }, []);

  const run = async (kind: "save" | "fetch") => {
    setBusy(kind);
    setError(null);
    setNotice(null);
    try {
      if (kind === "fetch") {
        const s = await api.fetchModels({
          gateway_url: gateway,
          provider,
          ...(apiKey ? { api_key: apiKey } : {}),
        });
        apply(s);
        setNotice(`Loaded ${s.models.length} models from the gateway.`);
      } else {
        const s = await api.saveLlm({
          gateway_url: gateway,
          provider,
          thinking_level: thinking,
          default_model: model,
          ...(apiKey ? { api_key: apiKey } : {}),
        });
        apply(s);
        setNotice("Settings saved.");
      }
    } catch (e) {
      setError(e instanceof ApiError ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-2xl font-semibold text-white">LLM Settings</h1>
        <p className="mt-1 text-sm text-slate-400">
          Point Senko at your model gateway, then press Fetch to load the models it serves.
        </p>
      </div>

      <Card className="space-y-5">
        <div className="grid gap-5 md:grid-cols-[1fr_200px]">
          <Field
            label="Gateway URL"
            hint="OpenAI-compatible base URL, e.g. https://openrouter.ai/api/v1 or http://litellm:4000/v1"
          >
            <input
              className={inputClass}
              value={gateway}
              onChange={(e) => setGateway(e.target.value)}
              placeholder="https://gateway.example.com/v1"
            />
          </Field>
          <Field label="API style">
            <select className={inputClass} value={provider} onChange={(e) => setProvider(e.target.value)}>
              {(meta?.providers ?? ["openai", "anthropic"]).map((p) => (
                <option key={p} value={p}>
                  {p === "openai" ? "OpenAI-compatible" : "Anthropic"}
                </option>
              ))}
            </select>
          </Field>
        </div>

        <Field
          label="API key"
          hint={
            settings?.api_key_set
              ? `A key is saved (${settings.api_key_hint || "hidden"}). Leave empty to keep it.`
              : "Stored on the Senko server only. It is never sent back to the browser."
          }
        >
          <div className="relative">
            <KeyRound className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-slate-500" />
            <input
              type="password"
              autoComplete="off"
              className={inputClass + " pl-9"}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder={settings?.api_key_set ? "••••••••" : "sk-..."}
            />
          </div>
        </Field>

        <div className="grid gap-5 md:grid-cols-2">
          <Field label="Thinking level" hint="Reasoning effort sent to models that support it.">
            <select className={inputClass} value={thinking} onChange={(e) => setThinking(e.target.value)}>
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
              settings?.fetched_at
                ? `${settings.models.length} models, fetched ${new Date(settings.fetched_at).toLocaleString()}`
                : "Press Fetch models to load the list."
            }
          >
            <select
              className={inputClass}
              value={model}
              onChange={(e) => setModel(e.target.value)}
              disabled={!settings?.models.length}
            >
              {!settings?.models.length && <option value="">No models loaded</option>}
              {settings?.models.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </Field>
        </div>

        <ErrorBox message={error} />
        {notice && <p className="text-sm text-bolt-bright">{notice}</p>}

        <div className="flex flex-wrap gap-2">
          <Button kind="ghost" onClick={() => run("fetch")} disabled={!gateway || busy !== null}>
            <Download className="h-4 w-4" />
            {busy === "fetch" ? "Fetching…" : "Fetch models"}
          </Button>
          <Button onClick={() => run("save")} disabled={busy !== null}>
            <Save className="h-4 w-4" />
            {busy === "save" ? "Saving…" : "Save"}
          </Button>
        </div>
      </Card>
    </div>
  );
}
