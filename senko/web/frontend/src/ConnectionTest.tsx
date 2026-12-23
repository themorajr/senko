import { useEffect, useRef, useState } from "react";
import { CircleCheck, CircleX, Plug, TriangleAlert } from "lucide-react";
import { api, ApiError, type LlmPing, type TargetTest } from "./api";
import { Button, Overlay, cx } from "./ui";

type Level = "ok" | "warn" | "fail";

const LEVELS: Record<Level, { box: string; text: string; Icon: typeof CircleCheck }> = {
  ok: { box: "border-emerald-500/40 bg-emerald-500/5", text: "text-emerald-300", Icon: CircleCheck },
  warn: { box: "border-amber-500/40 bg-amber-500/5", text: "text-amber-200", Icon: TriangleAlert },
  fail: { box: "border-red-500/40 bg-red-500/5", text: "text-red-300", Icon: CircleX },
};

export function errorText(e: unknown): string {
  if (e instanceof ApiError) return e.problems.map((p) => p.message).join(" ") || e.message;
  return e instanceof Error ? e.message : String(e);
}

const took = (ms: number) => (ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`);

/** "Ping" sent, "pong" back: what the model answered to the LLM profile's Test connection. */
export function PingResult({ result }: { result: LlmPing }) {
  const level = LEVELS[result.ok ? "ok" : "fail"];
  return (
    <div role="status" className={cx("space-y-2 rounded-lg border px-3 py-2.5 text-sm", level.box)}>
      <p className={cx("flex items-start gap-2 font-medium", level.text)}>
        <level.Icon className="mt-0.5 h-4 w-4 shrink-0" />
        <span className="[overflow-wrap:anywhere]">{result.ok ? `Connected to ${result.model}` : result.message}</span>
      </p>
      {result.ok ? (
        <div className="flex flex-wrap items-center gap-2 pl-6 font-mono text-xs">
          <span className="rounded border border-line-strong bg-ink px-2 py-1 text-slate-300">ping</span>
          <span className="text-slate-500">{took(result.ms ?? 0)}</span>
          <span className="rounded border border-bolt/50 bg-bolt/10 px-2 py-1 text-bolt-bright [overflow-wrap:anywhere]">
            {result.reply || "(empty answer)"}
          </span>
          <span className="font-sans text-slate-500">
            {result.input_tokens} tokens in, {result.output_tokens} out
          </span>
        </div>
      ) : (
        result.detail && <p className="pl-6 font-mono text-xs text-slate-400 [overflow-wrap:anywhere]">{result.detail}</p>
      )}
    </div>
  );
}

const MAX_TESTS = 10; // bulk targets: one after the other, so keep it short

type Row = { target: string; result?: TargetTest; error?: string };

/** Test connection under the Target field: reaches each target from the scan's own network. */
export function TargetConnection({ targets, exclude }: { targets: string[]; exclude: string[] }) {
  const [rows, setRows] = useState<Row[]>([]);
  const [busy, setBusy] = useState(false);
  const turn = useRef(0);
  const key = JSON.stringify([targets, exclude]);

  // A result only speaks for the text it was made from.
  useEffect(() => {
    turn.current += 1;
    setRows([]);
    setBusy(false);
  }, [key]);
  useEffect(() => () => void (turn.current += 1), []);

  const list = targets.slice(0, MAX_TESTS);
  const run = async () => {
    const mine = ++turn.current;
    setBusy(true);
    setRows(list.map((target) => ({ target })));
    for (const target of list) {
      let row: Row;
      try {
        row = { target, result: await api.testTarget(target, exclude) };
      } catch (e) {
        row = { target, error: errorText(e) };
      }
      if (turn.current !== mine) return;
      setRows((old) => old.map((r) => (r.target === target ? row : r)));
    }
    setBusy(false);
  };

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
        <Button kind="ghost" size="sm" onClick={() => void run()} disabled={busy || !targets.length}>
          <Plug className="h-4 w-4" /> {busy ? "Testing…" : "Test connection"}
        </Button>
        <span className="text-xs text-slate-500">
          {targets.length > MAX_TESTS ? `Tests the first ${MAX_TESTS} targets. Uses no tokens.` : "Checks that a scan can reach it. Uses no tokens."}
        </span>
      </div>
      {rows.map((row) => (
        <TargetResult key={row.target} row={row} named={rows.length > 1} />
      ))}
    </div>
  );
}

function hostOf(url?: string) {
  try {
    return new URL(url ?? "").host;
  } catch {
    return "";
  }
}

function TargetResult({ row, named }: { row: Row; named: boolean }) {
  const [large, setLarge] = useState(false);
  const { result, error } = row;
  if (!result && !error)
    return (
      <p role="status" className="rounded-lg border border-line px-3 py-2.5 text-sm text-slate-400 [overflow-wrap:anywhere]">
        Opening {row.target} from the scan network…
      </p>
    );
  const level = LEVELS[result?.level ?? "fail"];
  const image = result?.image ? `data:image/jpeg;base64,${result.image}` : null;
  const moved = result?.final_url && hostOf(result.final_url) !== hostOf(result.url) ? result.final_url : null;
  return (
    <div role="status" className={cx("flex flex-wrap gap-3 rounded-lg border p-3 text-sm", level.box)}>
      {image && (
        <button
          type="button"
          onClick={() => setLarge(true)}
          title="Show larger"
          className="h-fit w-44 shrink-0 overflow-hidden rounded border border-line-strong bg-white hover:border-bolt"
        >
          <img src={image} alt={`The page at ${row.target}`} className="block aspect-[16/10] w-full object-cover object-top" />
        </button>
      )}
      <div className="min-w-[200px] flex-1 space-y-1">
        {named && <p className="font-mono text-xs text-slate-400 [overflow-wrap:anywhere]">{row.target}</p>}
        <p className={cx("flex items-start gap-2 font-medium", level.text)}>
          <level.Icon className="mt-0.5 h-4 w-4 shrink-0" />
          <span className="[overflow-wrap:anywhere]">{error ?? result?.message}</span>
        </p>
        {result && (
          <div className="space-y-0.5 text-xs text-slate-400 [overflow-wrap:anywhere]">
            {result.title && <p className="text-slate-200">{result.title}</p>}
            {(result.addresses?.length || result.ms !== undefined) && (
              <p className="font-mono">{[result.addresses?.[0], result.ms !== undefined && took(result.ms), result.server].filter(Boolean).join(" · ")}</p>
            )}
            {moved && <p>Redirects to {moved}</p>}
            {result.tls && <p>The certificate is not trusted ({result.tls}).</p>}
            {result.detail && <p className="font-mono">{result.detail}</p>}
            {result.image_error && <p>No picture: {result.image_error}.</p>}
            {result.from === "server" && (
              <p>Tested from the Senko server, because this Senko runs scans without its Docker setup. The scan sandbox may see a different network.</p>
            )}
          </div>
        )}
      </div>
      {large && image && (
        <Overlay onClose={() => setLarge(false)} className="z-[60] flex items-center justify-center bg-black/75 p-4">
          <figure className="max-h-full w-full max-w-5xl overflow-auto rounded-lg border border-line-strong bg-panel" role="dialog" aria-label="Page picture">
            <figcaption className="flex items-center justify-between gap-3 px-4 py-2 text-sm text-slate-300">
              <span className="truncate font-mono text-xs">{result?.final_url ?? row.target}</span>
              <Button kind="ghost" size="sm" onClick={() => setLarge(false)}>
                Close
              </Button>
            </figcaption>
            <img src={image} alt={`The page at ${row.target}`} className="block w-full" />
          </figure>
        </Overlay>
      )}
    </div>
  );
}
