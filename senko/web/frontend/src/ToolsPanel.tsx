import { useEffect, useState } from "react";
import { ChevronDown, ChevronRight, Search, Trash2, Wrench } from "lucide-react";
import { api, ApiError, type AgentTool, type AgentToolDetail } from "./api";
import { Button, Card, EmptyState, ErrorBox, Toggle, cx, inputClass } from "./ui";

// Tool library (v0.9.0): scripts the agents saved so the team can run them again.
// One library for every target: each tool shows the target it was made on, and any
// mission can use it. Kept deliberately plain: a list, the source, delete.

function ago(iso: string | null): string {
  if (!iso) return "never";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

export default function ToolsPanel({ targetId, live }: { targetId: string; live: boolean }) {
  const [tools, setTools] = useState<AgentTool[] | null>(null);
  const [limit, setLimit] = useState(200);
  const [query, setQuery] = useState("");
  const [openId, setOpenId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = () =>
    api
      .tools(targetId, query.trim())
      .then((r) => {
        setTools(r.tools);
        setLimit(r.limit);
        setError(null);
      })
      .catch((e) => setError(e instanceof ApiError ? e.message : String(e)));

  useEffect(() => {
    const t = setTimeout(load, 200);
    if (!live) return () => clearTimeout(t);
    const timer = setInterval(load, 8000);
    return () => {
      clearTimeout(t);
      clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [targetId, query, live]);

  return (
    <div className="space-y-3">
      <div className="flex items-start gap-3 text-sm text-slate-400">
        <Wrench className="mt-0.5 h-4 w-4 shrink-0 text-bolt" />
        <span>
          Scripts the agents saved to reuse. One library for every target: tools from other targets show where they were
          made, and any mission can run them (inside its sandbox, under its own scope).
        </span>
      </div>
      <div className="relative max-w-sm">
        <Search className="pointer-events-none absolute left-2.5 top-2.5 h-4 w-4 text-slate-500" />
        <input className={cx(inputClass, "pl-8")} placeholder="Search tools" value={query} onChange={(e) => setQuery(e.target.value)} />
      </div>
      <ErrorBox message={error} />
      {!tools ? (
        <Card className="text-sm text-slate-500">Loading tools…</Card>
      ) : !tools.length ? (
        <EmptyState icon={query ? Search : Wrench} title={query ? "No tool matches" : "No tools yet"}>
          {query ? "Try another word." : "Strikers save a script here when it worked and could help again; the next agents pick it up with list_tools."}
        </EmptyState>
      ) : (
        <div className="overflow-x-auto rounded-xl border border-line">
          <table className="w-full min-w-[680px] text-sm">
            <thead className="bg-panel text-left senko-eyebrow text-slate-500">
              <tr>
                <th className="px-3 py-2">Tool</th>
                <th className="px-3 py-2">Made by</th>
                <th className="px-3 py-2 text-right">Worked</th>
                <th className="px-3 py-2">Last used</th>
                <th className="px-3 py-2">On</th>
              </tr>
            </thead>
            <tbody>
              {tools.map((t) => (
                <ToolRow
                  key={t.id}
                  tool={t}
                  open={openId === t.id}
                  onToggle={() => setOpenId(openId === t.id ? null : t.id)}
                  onChanged={load}
                  onError={setError}
                />
              ))}
            </tbody>
          </table>
          <div className="border-t border-line bg-panel px-3 py-1.5 text-xs text-slate-500">
            {tools.length} tool{tools.length === 1 ? "" : "s"}
            {query ? " found" : ` of ${limit} max`}
          </div>
        </div>
      )}
    </div>
  );
}

function ToolRow({
  tool,
  open,
  onToggle,
  onChanged,
  onError,
}: {
  tool: AgentTool;
  open: boolean;
  onToggle: () => void;
  onChanged: () => void;
  onError: (msg: string | null) => void;
}) {
  const fail = (e: unknown) => onError(e instanceof ApiError ? e.message : String(e));
  const origin = tool.from_this_target ? "this target" : tool.origin_target_name ?? "a deleted target";
  return (
    <>
      <tr className={cx("cursor-pointer border-t border-line hover:bg-white/[0.02]", !tool.enabled && "opacity-50")} onClick={onToggle}>
        <td className="px-3 py-2 align-top">
          <div className="flex items-center gap-1.5">
            {open ? <ChevronDown className="h-4 w-4 text-slate-500" /> : <ChevronRight className="h-4 w-4 text-slate-500" />}
            <span className="font-mono text-slate-100">{tool.name}</span>
            <span className="rounded border border-line px-1 text-[10px] uppercase text-slate-400">{tool.language}</span>
            <span className="text-xs text-slate-500">v{tool.version}</span>
            {tool.based_on && <span className="text-xs text-slate-500">from {tool.based_on}</span>}
          </div>
          <p className="ml-5 mt-0.5 line-clamp-2 text-slate-400">{tool.description}</p>
        </td>
        <td className="px-3 py-2 align-top text-slate-300">
          {tool.created_by}
          <div className="text-xs text-slate-500">on {origin}</div>
        </td>
        <td className="px-3 py-2 text-right align-top font-mono text-slate-300">
          {tool.ok_count}/{tool.uses}
        </td>
        <td className="px-3 py-2 align-top text-slate-400">{ago(tool.last_used_at)}</td>
        <td className="px-3 py-2 align-top" onClick={(e) => e.stopPropagation()}>
          <Toggle
            on={tool.enabled}
            onChange={(on) =>
              api
                .setToolEnabled(tool.id, on)
                .then(onChanged)
                .catch(fail)
            }
          />
        </td>
      </tr>
      {open && (
        <tr className="border-t border-line bg-black/30">
          <td colSpan={5} className="px-3 py-3">
            <ToolDetail
              id={tool.id}
              onDeleted={() => {
                onToggle();
                onChanged();
              }}
              onError={fail}
            />
          </td>
        </tr>
      )}
    </>
  );
}

function ToolDetail({ id, onDeleted, onError }: { id: string; onDeleted: () => void; onError: (e: unknown) => void }) {
  const [detail, setDetail] = useState<AgentToolDetail | null>(null);
  const [version, setVersion] = useState<number | null>(null);
  const [source, setSource] = useState<string>("");

  useEffect(() => {
    api
      .tool(id)
      .then((d) => {
        setDetail(d);
        setVersion(d.version);
        setSource(d.source);
      })
      .catch(onError);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  if (!detail) return <p className="text-sm text-slate-500">Loading…</p>;

  const pick = (v: number) => {
    setVersion(v);
    if (v === detail.version) {
      setSource(detail.source);
      return;
    }
    api
      .toolVersion(id, v)
      .then((row) => setSource(row.source ?? ""))
      .catch(onError);
  };
  const saved = detail.versions.find((v) => v.version === version);

  return (
    <div className="space-y-2 text-sm">
      {detail.usage && (
        <p className="text-slate-300">
          <span className="text-slate-500">Usage: </span>
          <span className="font-mono">{detail.usage}</span>
        </p>
      )}
      <div className="flex flex-wrap items-center gap-3 text-xs text-slate-500">
        {detail.versions.length > 1 && (
          <select
            className="rounded border border-line bg-ink px-2 py-1 text-slate-200"
            value={version ?? detail.version}
            onChange={(e) => pick(Number(e.target.value))}
          >
            {detail.versions.map((v) => (
              <option key={v.version} value={v.version}>
                v{v.version}
                {v.version === detail.version ? " (current)" : ""}
              </option>
            ))}
          </select>
        )}
        {saved && (
          <span>
            saved by {saved.saved_by} {ago(saved.created_at)}
          </span>
        )}
        {detail.tags.length > 0 && <span>tags: {detail.tags.join(", ")}</span>}
        <span className="ml-auto">
          <Button
            kind="danger"
            onClick={() => {
              if (!window.confirm(`Delete tool ${detail.name} and all its versions? Agents can no longer use it.`)) return;
              api.deleteTool(id).then(onDeleted).catch(onError);
            }}
          >
            <Trash2 className="h-3.5 w-3.5" /> Delete
          </Button>
        </span>
      </div>
      <pre className="max-h-[28rem] overflow-auto rounded-lg border border-line bg-black/50 p-3 font-mono text-xs text-slate-200">{source}</pre>
    </div>
  );
}
