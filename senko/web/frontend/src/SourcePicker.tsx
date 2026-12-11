import { useEffect, useRef, useState } from "react";
import {
  ChevronRight,
  CornerLeftUp,
  Download,
  FileArchive,
  Folder,
  FolderGit2,
  FolderOpen,
  FolderUp,
  X,
} from "lucide-react";
import { api, uploadSource, type SourceListing } from "./api";
import { Button, ErrorBox, cx } from "./ui";

/** Browse dialog: pick a folder under the server's sources folder. */
/** Folders that are rebuilt from the code (dependencies, caches): not uploaded. */
const SKIP_DIRS = new Set(["node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache"]);

export function SourcePicker({
  initial,
  tenantId,
  onPick,
  onClose,
}: {
  initial: string;
  tenantId?: string;
  onPick: (path: string) => void;
  onClose: () => void;
}) {
  const zipInput = useRef<HTMLInputElement>(null);
  const folderInput = useRef<HTMLInputElement>(null);
  const [progress, setProgress] = useState<number | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [reload, setReload] = useState(0);

  async function upload(form: FormData, skipped = 0) {
    if (tenantId) form.append("tenant_id", tenantId);
    setError(null);
    setNotice(null);
    setProgress(0);
    try {
      const done = await uploadSource(form, setProgress);
      setNotice(
        `Uploaded ${done.files} file${done.files === 1 ? "" : "s"} to ${done.path}` +
          (skipped ? ` (skipped ${skipped} in node_modules, venv and caches)` : ""),
      );
      setPath(done.path);
      setReload((n) => n + 1);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setProgress(null);
    }
  }

  function onZip(files: FileList | null) {
    const file = files?.[0];
    if (!file) return;
    const form = new FormData();
    form.append("kind", "zip");
    form.append("file", file);
    void upload(form);
  }

  function onFolder(files: FileList | null) {
    if (!files?.length) return;
    const form = new FormData();
    form.append("kind", "folder");
    let skipped = 0;
    for (const file of Array.from(files)) {
      const rel = file.webkitRelativePath || file.name;
      if (rel.split("/").some((part) => SKIP_DIRS.has(part))) {
        skipped += 1;
        continue;
      }
      form.append("files", file);
      form.append("paths", rel);
    }
    void upload(form, skipped);
  }

  const [path, setPath] = useState(initial);
  const [listing, setListing] = useState<SourceListing | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [showHidden, setShowHidden] = useState(false);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    api
      .sources(path)
      .then((l) => {
        if (!alive) return;
        setListing(l);
        setError(l.error);
      })
      .catch((e: Error) => {
        if (!alive) return;
        // A saved folder that no longer exists: fall back to the root.
        if (path) setPath("");
        else setError(e.message);
      })
      .finally(() => alive && setLoading(false));
    return () => {
      alive = false;
    };
  }, [path, reload]);

  const crumbs = path ? path.split("/") : [];
  const dirs = (listing?.dirs ?? []).filter((d) => showHidden || !d.hidden);

  return (
    <div className="senko-overlay fixed inset-0 z-[60] flex items-center justify-center bg-black/70 p-4" onClick={onClose}>
      <div
        className="flex max-h-[80vh] w-full max-w-xl flex-col rounded-xl border border-line bg-panel shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-line px-5 py-3">
          <div>
            <div className="text-sm font-semibold text-slate-100">Choose the source-code folder</div>
            <div className="mt-0.5 font-mono text-[11px] text-slate-500">{listing?.root ?? "…"}</div>
          </div>
          <button className="text-slate-500 hover:text-slate-200" onClick={onClose} aria-label="Close">
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-1 border-b border-line px-5 py-2 text-xs">
          <button className="text-bolt hover:text-bolt-bright" onClick={() => setPath("")}>
            sources
          </button>
          {crumbs.map((c, i) => (
            <span key={i} className="flex items-center gap-1">
              <ChevronRight className="h-3 w-3 text-slate-600" />
              <button
                className={cx(i === crumbs.length - 1 ? "text-slate-100" : "text-bolt hover:text-bolt-bright")}
                onClick={() => setPath(crumbs.slice(0, i + 1).join("/"))}
              >
                {c}
              </button>
            </span>
          ))}
        </div>

        <div className="min-h-[220px] flex-1 overflow-y-auto px-2 py-2">
          {listing?.parent !== null && listing?.parent !== undefined && (
            <button
              className="flex w-full items-center gap-2 rounded-md px-3 py-1.5 text-left text-sm text-slate-400 hover:bg-white/5"
              onClick={() => setPath(listing.parent ?? "")}
            >
              <CornerLeftUp className="h-4 w-4" /> ..
            </button>
          )}
          {loading && !listing && <div className="px-3 py-2 text-sm text-slate-500">Loading…</div>}
          {listing && dirs.length === 0 && !error && (
            <div className="px-3 py-2 text-sm text-slate-500">No sub-folders here.</div>
          )}
          {dirs.map((d) => (
            <div key={d.path} className="group flex items-center rounded-md hover:bg-white/5">
              <button
                className="flex min-w-0 flex-1 items-center gap-2 px-3 py-1.5 text-left text-sm text-slate-200"
                onClick={() => setPath(d.path)}
                title={d.git ? "Git repository" : d.project ? "Looks like a project folder" : undefined}
              >
                {d.git ? (
                  <FolderGit2 className="h-4 w-4 text-bolt" />
                ) : d.project ? (
                  <FolderOpen className="h-4 w-4 text-bolt" />
                ) : (
                  <Folder className="h-4 w-4 text-slate-500" />
                )}
                <span className={cx("truncate", d.hidden && "text-slate-500")}>{d.name}</span>
                {d.git && <span className="ml-auto text-[10px] uppercase tracking-wide text-slate-500">git</span>}
              </button>
              <a
                href={api.sourceDownloadUrl(d.path)}
                download
                className="mr-2 rounded p-1 text-slate-500 opacity-0 hover:text-bolt-bright group-hover:opacity-100"
                title={`Download ${d.name} as ZIP`}
              >
                <Download className="h-3.5 w-3.5" />
              </a>
            </div>
          ))}
          {listing?.truncated && <div className="px-3 py-2 text-xs text-slate-500">Showing the first 500 folders.</div>}
        </div>

        <div className="space-y-3 border-t border-line px-5 py-3">
          <div className="flex flex-wrap items-center gap-2">
            <Button kind="ghost" disabled={progress !== null} onClick={() => zipInput.current?.click()}>
              <FileArchive className="h-4 w-4" /> Upload ZIP
            </Button>
            <Button kind="ghost" disabled={progress !== null} onClick={() => folderInput.current?.click()}>
              <FolderUp className="h-4 w-4" /> Upload folder
            </Button>
            {path && (
              <a
                href={api.sourceDownloadUrl(path)}
                download
                className="ml-auto inline-flex items-center gap-1.5 text-xs text-bolt hover:text-bolt-bright"
              >
                <Download className="h-3.5 w-3.5" /> Download "{crumbs[crumbs.length - 1]}" as ZIP
              </a>
            )}
            <input
              ref={zipInput}
              type="file"
              accept=".zip,application/zip"
              className="hidden"
              onChange={(e) => {
                onZip(e.target.files);
                e.target.value = "";
              }}
            />
            <input
              ref={(el) => {
                folderInput.current = el;
                el?.setAttribute("webkitdirectory", "");
              }}
              type="file"
              multiple
              className="hidden"
              onChange={(e) => {
                onFolder(e.target.files);
                e.target.value = "";
              }}
            />
          </div>
          {progress !== null && (
            <div className="space-y-1">
              <div className="h-1.5 overflow-hidden rounded bg-white/10">
                <div className="h-full bg-bolt transition-all" style={{ width: `${Math.round(progress * 100)}%` }} />
              </div>
              <div className="text-xs text-slate-400">
                {progress < 1 ? `Uploading… ${Math.round(progress * 100)}%` : "Unpacking on the server…"}
              </div>
            </div>
          )}
          {notice && <div className="text-xs text-emerald-300">{notice}</div>}
          <div className="text-[11px] text-slate-500">
            Uploads are stored as {listing?.root ?? "sources"}/&lt;client&gt;/&lt;name&gt;.
          </div>
          <ErrorBox message={error} />
          <div className="flex items-center gap-3">
            <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-slate-400">
              <input
                type="checkbox"
                className="h-3.5 w-3.5 accent-[#1fb6ff]"
                checked={showHidden}
                onChange={(e) => setShowHidden(e.target.checked)}
              />
              Show hidden
            </label>
            <div className="ml-auto flex gap-2">
              <Button kind="ghost" onClick={onClose}>
                Cancel
              </Button>
              <Button disabled={!path} onClick={() => onPick(path)}>
                Use {path ? `"${crumbs[crumbs.length - 1]}"` : "this folder"}
              </Button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
