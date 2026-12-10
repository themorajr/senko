"""Whitebox targets: the source-code folders a target can point at.

A whitebox target is a URL plus a folder of its source code. The folder must lie
under the *sources root*, the one directory the web UI may browse:

- ``SENKO_SOURCES_DIR`` names it. docker-compose sets it to ``/sources``, where it
  mounts the host folder ``SENKO_SOURCES`` (default ``./sources`` next to
  ``docker-compose.yml``).
- Without it (``senko serve`` on the host) the root is ``<data dir>/sources``.

Uploads (a ZIP or a whole folder from the browser) are unpacked into
``<root>/<client>/<name>``: member paths are checked (no absolute paths, ``..``
or symlinks), sizes are counted while writing (``SENKO_UPLOAD_MAX_MB``,
``SENKO_UPLOAD_MAX_FILES``), and the result is staged in a hidden folder and
moved into place only when complete. Any folder can be downloaded as a ZIP.

Targets store the folder *relative* to that root, so the same target keeps
working when the root moves. The browse API lists only directory names, never
file contents, and refuses anything that resolves outside the root (``..``,
symlinks). At run start the folder is handed to the engine as an extra
``--target <folder>``: the engine's own local-code (whitebox) scan mounts it into
the tool sandbox at ``/workspace/<folder name>``.
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath
from typing import IO, Any, BinaryIO


ROOT_ENV = "SENKO_SOURCES_DIR"
MAX_ENTRIES = 500
_GIT_MARKERS = (".git",)
_PROJECT_MARKERS = (
    ".git",
    "package.json",
    "pyproject.toml",
    "requirements.txt",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "composer.json",
    "Gemfile",
    "Cargo.toml",
    "*.csproj",
    "*.sln",
)


class SourceError(ValueError):
    """A folder that cannot be used (outside the root, missing, not mountable)."""


def sources_root(environ: dict[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    raw = (env.get(ROOT_ENV) or "").strip()
    return Path(raw).expanduser().resolve() if raw else Path.home().resolve()


def clean_rel(rel: str | None) -> str:
    """Normalise a folder path relative to the root ("" = the root itself)."""
    text = (rel or "").strip().replace("\\", "/")
    parts = [p for p in PurePosixPath(text).parts if p not in ("", ".", "/")]
    if any(p == ".." for p in parts):
        raise SourceError("The folder must be inside the sources folder.")
    return "/".join(parts)


def resolve(rel: str | None, root: Path | None = None) -> Path:
    """The absolute folder for ``rel``; raises SourceError if it leaves the root."""
    base = root or sources_root()
    path = (base / clean_rel(rel)).resolve()
    if not path.is_relative_to(base):
        raise SourceError("The folder must be inside the sources folder.")
    return path


def _looks_like_project(path: Path) -> bool:
    try:
        return any(
            any(path.glob(marker)) if "*" in marker else (path / marker).exists()
            for marker in _PROJECT_MARKERS
        )
    except OSError:
        return False


def browse(rel: str | None, root: Path | None = None) -> dict[str, Any]:
    """Sub-folders of ``rel`` for the Browse dialog (names only)."""
    base = root or sources_root()
    current = clean_rel(rel)
    info: dict[str, Any] = {
        "root": os.environ.get("SENKO_SOURCES_LABEL", "").strip() or str(base),
        "path": current,
        "parent": None if not current else "/".join(current.split("/")[:-1]),
        "dirs": [],
        "truncated": False,
        "error": None,
    }
    if not base.is_dir():
        info["error"] = f"The sources folder {base} does not exist."
        return info
    folder = resolve(current, base)
    if not folder.is_dir():
        raise SourceError("That folder does not exist.")
    dirs: list[dict[str, Any]] = []
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name.casefold())
    except OSError as exc:
        info["error"] = f"Cannot read this folder: {exc.strerror or exc}"
        return info
    for entry in entries:
        if len(dirs) >= MAX_ENTRIES:
            info["truncated"] = True
            break
        if entry.name.startswith(".senko-upload-"):
            continue  # an upload still being unpacked
        try:
            if not entry.is_dir() or not entry.resolve().is_relative_to(base):
                continue
        except OSError:
            continue
        child = f"{current}/{entry.name}" if current else entry.name
        dirs.append(
            {
                "name": entry.name,
                "path": child,
                "hidden": entry.name.startswith("."),
                "git": any((entry / m).exists() for m in _GIT_MARKERS),
                "project": _looks_like_project(entry),
            }
        )
    info["dirs"] = dirs
    return info


def check_source(rel: str | None, root: Path | None = None) -> Path:
    """The folder a whitebox target scans, validated the way the engine will."""
    if not clean_rel(rel):
        raise SourceError("Choose the source-code folder (not the sources folder itself).")
    path = resolve(rel, root)
    if not path.is_dir():
        raise SourceError(f"The folder '{clean_rel(rel)}' does not exist (any more).")
    from strix.interface.utils import check_mountable_dir  # noqa: PLC0415 - heavy import

    try:
        check_mountable_dir(path)
    except ValueError as exc:
        raise SourceError(str(exc)) from exc
    return path


# -- upload / download ------------------------------------------------------

UPLOAD_MAX_MB_ENV = "SENKO_UPLOAD_MAX_MB"
UPLOAD_MAX_FILES_ENV = "SENKO_UPLOAD_MAX_FILES"
DEFAULT_UPLOAD_MAX_MB = 2048
DEFAULT_UPLOAD_MAX_FILES = 100_000
_CHUNK = 1024 * 1024
_S_IFMT = 0o170000
_S_IFLNK = 0o120000
_WINDOWS_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"} | {f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10)}
)


def upload_limits(environ: dict[str, str] | None = None) -> tuple[int, int]:
    """(max bytes after unpacking, max files) for one upload."""
    env = os.environ if environ is None else environ

    def num(key: str, default: int) -> int:
        try:
            return max(1, int(str(env.get(key) or default).strip()))
        except ValueError:
            return default

    return num(UPLOAD_MAX_MB_ENV, DEFAULT_UPLOAD_MAX_MB) * 1024 * 1024, num(
        UPLOAD_MAX_FILES_ENV, DEFAULT_UPLOAD_MAX_FILES
    )


def folder_name(text: str | None, fallback: str = "upload") -> str:
    """A safe single folder name (letters of any script, digits, . _ -)."""
    # Letters, marks (Thai vowels and tone marks are marks) and digits of any script.
    kept = "".join(
        ch if ch in "._-" or unicodedata.category(ch)[0] in "LMN" else "-"
        for ch in (text or "").strip()
    )
    cleaned = re.sub(r"-{2,}", "-", kept).strip(".-_")[:80]
    stem, dot, rest = cleaned.partition(".")
    if stem.upper() in _WINDOWS_RESERVED:  # the folder may live on a Windows disk
        cleaned = f"{stem}_{dot}{rest}"
    return cleaned or fallback


def safe_member(name: str) -> str | None:
    """A relative POSIX path for an archive/upload member, or None to refuse it."""
    text = name.replace("\\", "/")
    if text.startswith("/") or re.match(r"^[A-Za-z]:", text) or "\x00" in text:
        return None
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def _strip_common_top(paths: list[str]) -> tuple[str | None, list[str]]:
    """``app/a.py, app/b/c.py`` -> (``app``, ``a.py, b/c.py``) when all share one top folder."""
    tops = {p.split("/", 1)[0] for p in paths}
    if len(tops) == 1 and all("/" in p for p in paths):
        top = tops.pop()
        return top, [p.split("/", 1)[1] for p in paths]
    return None, paths


class _Budget:
    def __init__(self, max_bytes: int, max_files: int) -> None:
        self.max_bytes, self.max_files = max_bytes, max_files
        self.bytes = self.files = 0

    def add_file(self) -> None:
        self.files += 1
        if self.files > self.max_files:
            raise SourceError(f"Too many files (limit {self.max_files}, {UPLOAD_MAX_FILES_ENV}).")

    def add_bytes(self, n: int) -> None:
        self.bytes += n
        if self.bytes > self.max_bytes:
            mb = self.max_bytes // (1024 * 1024)
            raise SourceError(f"The upload is larger than {mb} MB ({UPLOAD_MAX_MB_ENV}).")


def _copy(src: IO[bytes], dest: Path, budget: _Budget) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    budget.add_file()
    with dest.open("xb") as out:
        while chunk := src.read(_CHUNK):
            budget.add_bytes(len(chunk))
            out.write(chunk)


def _staging(parent: Path) -> Path:
    parent.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=".senko-upload-", dir=parent))


def _place(staging: Path, parent: Path, name: str) -> Path:
    """Move the finished upload to ``parent/name`` (``name-2``... when taken)."""
    dest, n = parent / name, 1
    while dest.exists():
        n += 1
        dest = parent / f"{name}-{n}"
    staging.rename(dest)
    return dest


def upload_parent(root: Path, tenant: str | None) -> Path:
    """Uploads are kept per client: ``<root>/<tenant>/<name>``."""
    return root / folder_name(tenant, "uploads")


def _writable(parent: Path, root: Path) -> None:
    probe = parent if parent.exists() else root
    if not os.access(probe, os.W_OK):
        raise SourceError(
            f"The sources folder {root} is read-only here. With Docker, remove ':ro' from "
            "the sources mount in docker-compose.yml."
        )


def _zip_members(zf: zipfile.ZipFile) -> list[tuple[zipfile.ZipInfo, str]]:
    """The regular files of an archive with their safe relative paths."""
    members: list[tuple[zipfile.ZipInfo, str]] = []
    for info in zf.infolist():
        if info.is_dir() or (info.external_attr >> 16) & _S_IFMT == _S_IFLNK:
            continue  # folders are implied; symlinks could point outside
        if info.flag_bits & 0x1:
            raise SourceError("Encrypted ZIP files are not supported.")
        rel = safe_member(info.filename)
        if rel is None:
            raise SourceError(f"Unsafe path in the ZIP: {info.filename!r}")
        members.append((info, rel))
    if not members:
        raise SourceError("The ZIP is empty.")
    return members


def save_zip(
    archive: BinaryIO, root: Path, tenant: str | None, name: str | None
) -> tuple[str, int]:
    """Unpack a ZIP upload into ``<root>/<tenant>/<name>``; returns (relative path, files)."""
    max_bytes, max_files = upload_limits()
    parent = upload_parent(root, tenant)
    _writable(parent, root)
    try:
        zf = zipfile.ZipFile(archive)
    except zipfile.BadZipFile as exc:
        raise SourceError("That file is not a valid ZIP archive.") from exc
    with zf:
        members = _zip_members(zf)
        top, rels = _strip_common_top([rel for _, rel in members])
        staging = _staging(parent)
        try:
            budget = _Budget(max_bytes, max_files)
            for (info, _), rel in zip(members, rels, strict=True):
                with zf.open(info) as src:
                    _copy(src, staging / rel, budget)
            dest = _place(staging, parent, folder_name(name or top, "upload"))
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    return dest.relative_to(root).as_posix(), budget.files


def save_files(
    files: list[tuple[str, BinaryIO]], root: Path, tenant: str | None, name: str | None
) -> tuple[str, int]:
    """Store a folder upload (relative path + content per file); returns (relative path, files)."""
    max_bytes, max_files = upload_limits()
    if not files:
        raise SourceError("The folder is empty.")
    parent = upload_parent(root, tenant)
    _writable(parent, root)
    rels: list[str] = []
    for path, _ in files:
        rel = safe_member(path)
        if rel is None:
            raise SourceError(f"Unsafe file path: {path!r}")
        rels.append(rel)
    if len(set(rels)) != len(rels):
        raise SourceError("The upload names the same file twice.")
    top, rels = _strip_common_top(rels)
    staging = _staging(parent)
    try:
        budget = _Budget(max_bytes, max_files)
        for (_, content), rel in zip(files, rels, strict=True):
            _copy(content, staging / rel, budget)
        dest = _place(staging, parent, folder_name(name or top, "upload"))
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return dest.relative_to(root).as_posix(), budget.files


def zip_folder(rel: str | None, root: Path) -> tuple[Path, str]:
    """Pack a folder under the root into a temporary ZIP; returns (zip path, download name)."""
    folder = resolve(rel, root)
    if not clean_rel(rel) or not folder.is_dir():
        raise SourceError("Choose a folder to download.")
    handle, tmp = tempfile.mkstemp(prefix="senko-source-", suffix=".zip")
    os.close(handle)
    out = Path(tmp)
    try:
        with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
                here = Path(dirpath)
                dirnames[:] = sorted(d for d in dirnames if not (here / d).is_symlink())
                for fname in sorted(filenames):
                    path = here / fname
                    if path.is_symlink() or not path.is_file():
                        continue
                    zf.write(path, (Path(folder.name) / path.relative_to(folder)).as_posix())
    except BaseException:
        out.unlink(missing_ok=True)
        raise
    return out, f"{folder_name(folder.name, 'source')}.zip"
