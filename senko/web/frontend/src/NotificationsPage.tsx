import { useEffect, useState } from "react";
import { Bell, CheckCircle2, KeyRound, Save, Send, ShieldAlert, Trash2 } from "lucide-react";
import { api, ApiError, type NotifySettings, type NotifySettingsIn } from "./api";
import { Button, Card, ErrorBox, Field, Toggle, cx, inputClass } from "./ui";

type Draft = Omit<NotifySettingsIn, "webhook_clear"> & { webhook_url: string };

const toDraft = (s: NotifySettings): Draft => ({
  enabled: s.enabled,
  min_severity: s.min_severity,
  on_run_finished: s.on_run_finished,
  on_run_failed: s.on_run_failed,
  mention: s.mention,
  // Links in Discord need an address the team can open; this browser's is a good default.
  public_url: s.public_url || s.public_url_env || window.location.origin,
  webhook_url: "",
});

function when(iso?: string | null) {
  if (!iso) return "";
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString();
}

function Row({ title, hint, on, onChange }: { title: string; hint: string; on: boolean; onChange: (on: boolean) => void }) {
  return (
    <div className="flex items-start justify-between gap-4 py-3">
      <div>
        <div className="text-sm font-medium text-slate-200">{title}</div>
        <div className="text-xs text-slate-500">{hint}</div>
      </div>
      <Toggle on={on} onChange={onChange} />
    </div>
  );
}

export default function NotificationsPage() {
  const [saved, setSaved] = useState<NotifySettings | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState<"save" | "test" | "clear" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [problems, setProblems] = useState<ApiError["problems"]>([]);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    api
      .notifications()
      .then((s) => {
        setSaved(s);
        setDraft(toDraft(s));
      })
      .catch((e) => setError(String(e.message ?? e)));
  }, []);

  if (!draft) {
    return (
      <div className="space-y-4">
        <h1 className="text-2xl font-semibold text-white">Notifications</h1>
        <ErrorBox message={error} />
      </div>
    );
  }

  const set = (patch: Partial<Draft>) => setDraft((d) => (d ? { ...d, ...patch } : d));

  const run = async (kind: "save" | "test" | "clear") => {
    setBusy(kind);
    setError(null);
    setProblems([]);
    setNotice(null);
    try {
      const url = draft.webhook_url.trim();
      if (kind === "test") {
        const res = await api.testNotification({
          ...(url ? { webhook_url: url } : {}),
          mention: draft.mention.trim(),
          public_url: draft.public_url.trim(),
        });
        setSaved(res);
        setNotice(
          url && url !== "" ? "Test message sent. Check the Discord channel, then click Save to keep this webhook." : "Test message sent. Check the Discord channel."
        );
        return;
      }
      const res = await api.saveNotifications({
        ...draft,
        mention: draft.mention.trim(),
        public_url: draft.public_url.trim(),
        webhook_url: kind === "save" && url ? url : undefined,
        webhook_clear: kind === "clear",
      });
      setSaved(res);
      setDraft(toDraft(res));
      setNotice(kind === "clear" ? "Webhook removed. Nothing will be posted." : "Saved.");
    } catch (e) {
      if (e instanceof ApiError) setProblems(e.problems);
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(null);
    }
  };

  const status = saved?.status ?? {};
  const lastError = status.last_error && (!status.last_ok_at || (status.last_error_at ?? "") > status.last_ok_at);
  const active = draft.enabled && (saved?.webhook_set || draft.webhook_url.trim() !== "");

  return (
    <div className="max-w-3xl space-y-6">
      <div>
        <h1 className="flex items-center gap-2 text-2xl font-semibold text-white">
          <Bell className="h-6 w-6 text-bolt" /> Notifications
        </h1>
        <p className="mt-1 text-sm text-slate-400">
          Post to a Discord channel the moment a run reports a new Critical finding, and when a run finishes or fails.
        </p>
      </div>

      <Card className="space-y-4">
        <div className="flex items-center justify-between gap-4">
          <h2 className="font-semibold text-white">Discord webhook</h2>
          <span
            className={cx(
              "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-xs",
              active ? "border-emerald-500/40 bg-emerald-500/10 text-emerald-300" : "border-line text-slate-400"
            )}
          >
            {active ? "On" : "Off"}
          </span>
        </div>

        <Field
          label="Webhook URL"
          name="webhook_url"
          problems={problems}
          hint="Discord: Channel settings > Integrations > Webhooks > New Webhook > Copy Webhook URL. Kept on the server only; it is never shown again."
        >
          <input
            className={inputClass}
            type="password"
            autoComplete="off"
            spellCheck={false}
            value={draft.webhook_url}
            onChange={(e) => set({ webhook_url: e.target.value })}
            placeholder={
              saved?.webhook_set ? `Saved (${saved.webhook_hint}). Paste a new URL to replace it.` : "https://discord.com/api/webhooks/…"
            }
          />
        </Field>
        {saved?.webhook_set && (
          <div className="flex items-center gap-2 text-xs text-slate-400">
            <KeyRound className="h-3.5 w-3.5 text-bolt" /> Webhook saved: <span className="font-mono">{saved.webhook_hint}</span>
          </div>
        )}

        <div className="grid gap-4 sm:grid-cols-2">
          <Field
            label="Senko URL (for links)"
            name="public_url"
            problems={problems}
            hint="The address your team opens Senko at. Messages link to the target's page."
          >
            <input className={inputClass} value={draft.public_url} onChange={(e) => set({ public_url: e.target.value })} placeholder="http://senko.lan:8080" />
          </Field>
          <Field
            label="Mention (optional)"
            name="mention"
            problems={problems}
            hint="@here, @everyone, <@&ROLE_ID> or <@USER_ID>. Used for new findings and failed runs."
          >
            <input className={inputClass} value={draft.mention} onChange={(e) => set({ mention: e.target.value })} placeholder="<@&123456789012345678>" />
          </Field>
        </div>

        <div className="divide-y divide-line border-y border-line">
          <Row title="Send notifications" hint="Master switch. Off keeps the webhook saved but posts nothing." on={draft.enabled} onChange={(enabled) => set({ enabled })} />
          <div className="flex items-start justify-between gap-4 py-3">
            <div>
              <div className="flex items-center gap-1.5 text-sm font-medium text-slate-200">
                <ShieldAlert className="h-4 w-4 text-[#ff4d6d]" /> New findings, sent immediately
              </div>
              <div className="text-xs text-slate-500">Posted within seconds of the agent reporting it, while the run is still going.</div>
            </div>
            <select
              className={cx(inputClass, "max-w-[11rem]")}
              value={draft.min_severity}
              onChange={(e) => set({ min_severity: e.target.value as Draft["min_severity"] })}
            >
              <option value="critical">Critical only</option>
              <option value="high">High and Critical</option>
            </select>
          </div>
          <Row title="Run finished" hint="Completed or stopped, with the finding counts." on={draft.on_run_finished} onChange={(on_run_finished) => set({ on_run_finished })} />
          <Row title="Run failed" hint="The engine stopped with an error. Details stay in the run log." on={draft.on_run_failed} onChange={(on_run_failed) => set({ on_run_failed })} />
        </div>

        <p className="text-xs text-slate-500">
          Messages include tenant, target, finding title, severity, CVSS and a link. They never include PoC payloads, requests,
          endpoints, logs or credentials, and the target's saved secrets are masked in titles.
        </p>

        <ErrorBox message={error} />
        {notice && (
          <div className="flex items-center gap-2 rounded-lg border border-emerald-500/30 bg-emerald-500/5 px-3 py-2 text-sm text-emerald-300">
            <CheckCircle2 className="h-4 w-4" /> {notice}
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2">
          <Button onClick={() => run("save")} disabled={busy !== null}>
            <Save className="h-4 w-4" /> {busy === "save" ? "Saving…" : "Save"}
          </Button>
          <Button kind="ghost" onClick={() => run("test")} disabled={busy !== null || (!saved?.webhook_set && !draft.webhook_url.trim())}>
            <Send className="h-4 w-4" /> {busy === "test" ? "Sending…" : "Send test"}
          </Button>
          {saved?.webhook_set && (
            <Button kind="danger" onClick={() => run("clear")} disabled={busy !== null}>
              <Trash2 className="h-4 w-4" /> Remove webhook
            </Button>
          )}
        </div>
      </Card>

      {(status.last_ok_at || status.last_error) && (
        <Card className="space-y-1 text-sm">
          <h2 className="font-semibold text-white">Last delivery</h2>
          {status.last_ok_at && <div className="text-slate-300">Delivered: {when(status.last_ok_at)}</div>}
          {lastError && (
            <div className="text-red-300">
              Failed {when(status.last_error_at)}: {status.last_error}
            </div>
          )}
        </Card>
      )}
    </div>
  );
}
