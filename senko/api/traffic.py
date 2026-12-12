"""Traffic page (STEP 8): the HTTP requests a run's agents sent.

The engine copies the sandbox proxy history into ``<run dir>/traffic.jsonl`` and
``traffic_raw.jsonl`` while it runs (``strix/core/traffic_log.py``). This module
reads, filters and summarises it. Each request is marked in or out of the
target's scope (the target's own guard template), so out-of-scope calls stand out.

A busy run writes hundreds of thousands of lines and the page polls every 4 s, so
the parsed index is cached per run dir and only the bytes appended since the last
read are parsed (``_Index``). Requests the engine counted but did not write (over
its ``SENKO_TRAFFIC_MAX`` cap) still count in the totals (``summary.not_recorded``).
"""

from __future__ import annotations

import json
import threading
from collections import Counter, OrderedDict
from typing import TYPE_CHECKING, Any

from strix.core.scope_guard import ScopeGuard
from strix.core.traffic_log import INDEX_FILE, RAW_FILE, STATE_FILE, status_class


if TYPE_CHECKING:
    from pathlib import Path


PAGE_LIMIT = 500
CACHED_RUNS = 2
READ_CHUNK = 8 * 1024 * 1024
# A line of traffic.jsonl, kept as a tuple in this order (a dict per row costs ~3x more).
FIELDS = (
    "id",
    "seq",
    "at",
    "method",
    "scheme",
    "host",
    "port",
    "path",
    "query",
    "source",
    "status",
    "length",
    "ms",
)
_SHARED = ("at", "method", "scheme", "host", "query", "source")
_STATUS_CLASSES = ("1xx", "2xx", "3xx", "4xx", "5xx", "none")


def _guard_config(target: dict[str, Any]) -> dict[str, Any] | None:
    if not target.get("scope"):
        return None
    return {
        "template": target.get("guard_template") or "strict",
        "scope": target.get("scope") or [],
        "exclude": target.get("exclude") or [],
    }


def _guard(target: dict[str, Any]) -> ScopeGuard | None:
    config = _guard_config(target)
    if config is None:
        return None
    try:
        return ScopeGuard.from_config(config)
    except (ValueError, TypeError):
        return None


def url_of(row: dict[str, Any]) -> str:
    scheme = row.get("scheme") or "http"
    port = row.get("port")
    default = (scheme == "https" and port == 443) or (scheme == "http" and port == 80)
    host = str(row.get("host") or "")
    netloc = host if default or not port else f"{host}:{port}"
    query = f"?{row['query']}" if row.get("query") else ""
    return f"{scheme}://{netloc}{row.get('path') or '/'}{query}"


def _utc(at: Any) -> Any:
    """Lines written before v0.9.0d carry Caido's naive UTC time: add the offset."""
    if not isinstance(at, str) or len(at) < 19:
        return at
    tail = at[19:]
    if "+" in tail or "-" in tail or tail.endswith("Z"):
        return at
    return at + "+00:00"


class _Index:
    """One run's parsed ``traffic.jsonl``, grown by reading only appended bytes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock = threading.Lock()
        self._clear()

    def _clear(self) -> None:
        self.offset = 0
        self.ident: tuple[int, int] | None = None
        self.rows: list[tuple[Any, ...]] = []  # FIELDS, oldest first
        self.in_scope: list[bool | None] = []
        self.raw: dict[str, tuple[int, int]] = {}  # id -> (raw_at, raw_len)
        self.strings: dict[str, str] = {}  # one copy of repeated values (host, method, ...)
        self.by_id: dict[str, int] = {}
        self.methods: Counter[str] = Counter()
        self.status: Counter[str] = Counter()
        self.hosts: Counter[str] = Counter()
        self.scope_key = ""
        self.scope_done = 0
        self.out_of_scope = 0

    def refresh(self) -> None:
        try:
            stat = self.path.stat()
        except OSError:
            self._clear()
            return
        ident = (stat.st_dev, stat.st_ino)
        if self.ident is not None and (ident != self.ident or stat.st_size < self.offset):
            self._clear()  # the file was replaced or cut
        self.ident = ident
        with self.path.open("rb") as fh:
            while self.offset < stat.st_size:
                fh.seek(self.offset)
                data = fh.read(min(READ_CHUNK, stat.st_size - self.offset))
                end = data.rfind(b"\n")
                if end < 0:
                    if len(data) >= READ_CHUNK:  # a huge broken line: skip it
                        self.offset += len(data)
                        continue
                    return  # only a line being written right now
                self.offset += end + 1
                for line in data[: end + 1].splitlines():
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(row, dict) and row.get("id"):
                        self._add(row)

    def _add(self, row: dict[str, Any]) -> None:
        rid = str(row["id"])
        at, size = row.get("raw_at"), row.get("raw_len")
        if isinstance(at, int) and isinstance(size, int):
            self.raw[rid] = (at, size)
        row["id"] = rid
        row["at"] = _utc(row.get("at"))
        for key in _SHARED:
            value = row.get(key)
            if isinstance(value, str):
                row[key] = self.strings.setdefault(value, value)
        self.by_id[rid] = len(self.rows)
        self.rows.append(tuple(row.get(f) for f in FIELDS))
        self.in_scope.append(None)
        self.methods[str(row.get("method") or "")] += 1
        self.status[status_class(row.get("status"))] += 1
        self.hosts[str(row.get("host") or "")] += 1

    def row(self, pos: int) -> dict[str, Any]:
        """The public form of one line (``url``, ``status_class``, ``in_scope``, ``has_raw``)."""
        row = dict(zip(FIELDS, self.rows[pos], strict=True))
        row["url"] = url_of(row)
        row["status_class"] = status_class(row.get("status"))
        row["in_scope"] = self.in_scope[pos]
        row["has_raw"] = row["id"] in self.raw
        return row

    def mark_scope(self, target: dict[str, Any]) -> None:
        """Set ``in_scope`` on rows not marked yet; start over when the scope changed."""
        config = _guard_config(target)
        key = json.dumps(config, sort_keys=True, default=str)
        if key != self.scope_key:
            self.scope_key, self.scope_done, self.out_of_scope = key, 0, 0
        if self.scope_done == len(self.rows):
            return
        guard = _guard(target)
        for pos in range(self.scope_done, len(self.rows)):
            value = (
                guard.allows_url(url_of(dict(zip(FIELDS, self.rows[pos], strict=True))))
                if guard
                else None
            )
            self.in_scope[pos] = value
            self.out_of_scope += value is False
        self.scope_done = len(self.rows)


_CACHE: OrderedDict[str, _Index] = OrderedDict()
_CACHE_LOCK = threading.Lock()


def _index(run_dir: Path) -> _Index:
    path = run_dir / INDEX_FILE
    key = str(path)
    with _CACHE_LOCK:
        index = _CACHE.get(key)
        if index is None:
            index = _CACHE[key] = _Index(path)
        _CACHE.move_to_end(key)
        while len(_CACHE) > CACHED_RUNS:
            _CACHE.popitem(last=False)
    return index


def _not_recorded(run_dir: Path) -> dict[str, int]:
    """Requests the engine counted but did not write (over its cap), by status class."""
    try:
        state = json.loads((run_dir / ".state" / STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    dropped = state.get("dropped") if isinstance(state, dict) else None
    if not isinstance(dropped, dict):
        return {}
    out: dict[str, int] = {}
    for key, value in dropped.items():
        try:
            out[str(key)] = max(0, int(value))
        except (TypeError, ValueError):
            continue
    return out


def read_rows(run_dir: Path | None) -> list[dict[str, Any]]:
    """Every recorded request, oldest first (copies, with ``url`` and ``status_class``)."""
    if run_dir is None:
        return []
    index = _index(run_dir)
    with index.lock:
        index.refresh()
        return [index.row(pos) for pos in range(len(index.rows))]


_METHOD, _STATUS = FIELDS.index("method"), FIELDS.index("status")


def _matches(index: _Index, pos: int, q: str, method: str, status: str, scope: str) -> bool:
    line = index.rows[pos]
    if method and str(line[_METHOD] or "").upper() != method:
        return False
    if status and status_class(line[_STATUS]) != status:
        return False
    if scope == "in" and index.in_scope[pos] is False:
        return False
    if scope == "out" and index.in_scope[pos] is not False:
        return False
    return not q or q in url_of(dict(zip(FIELDS, line, strict=True))).lower()


def list_traffic(
    run_dir: Path | None,
    target: dict[str, Any],
    *,
    q: str = "",
    method: str = "",
    status: str = "",
    scope: str = "",
    offset: int = 0,
    limit: int = 200,
) -> dict[str, Any]:
    """Filtered requests, newest first, with totals for the filter bar."""
    limit = max(1, min(limit, PAGE_LIMIT))
    offset = max(0, offset)
    q, method, status = q.strip().lower(), method.strip().upper(), status.strip()
    if run_dir is None:
        summary: dict[str, Any] = {
            "total": 0,
            "recorded": 0,
            "not_recorded": 0,
            "out_of_scope": 0,
            "methods": {},
            "status": dict.fromkeys(_STATUS_CLASSES, 0),
            "hosts": [],
        }
        return {"ready": False, "summary": summary, "matched": 0, "offset": offset, "requests": []}
    index = _index(run_dir)
    dropped = _not_recorded(run_dir)
    not_recorded = sum(dropped.values())
    with index.lock:
        index.refresh()
        index.mark_scope(target)
        rows = index.rows
        summary = {
            "total": len(rows) + not_recorded,
            "recorded": len(rows),
            "not_recorded": not_recorded,
            "out_of_scope": index.out_of_scope,
            "methods": dict(index.methods.most_common()),
            "status": {c: index.status[c] + dropped.get(c, 0) for c in _STATUS_CLASSES},
            "hosts": [{"host": h, "count": n} for h, n in index.hosts.most_common(20)],
        }
        if not (q or method or status or scope in {"in", "out"}):
            matched = len(rows)
            stop = max(0, matched - offset)
            picked = list(range(stop - 1, max(0, stop - limit) - 1, -1))
        else:
            matched = 0
            picked = []
            for pos in range(len(rows) - 1, -1, -1):
                if _matches(index, pos, q, method, status, scope):
                    if offset <= matched < offset + limit:
                        picked.append(pos)
                    matched += 1
        page = [index.row(pos) for pos in picked]
    return {
        "ready": (run_dir / INDEX_FILE).is_file(),
        "summary": summary,
        "matched": matched,
        "offset": offset,
        "requests": page,
    }


def get_request(run_dir: Path | None, target: dict[str, Any], request_id: str) -> dict[str, Any]:
    """One request with its raw request/response (``None`` when not recorded)."""
    if run_dir is None:
        raise KeyError(request_id)
    index = _index(run_dir)
    with index.lock:
        index.refresh()
        pos = index.by_id.get(request_id)
        if pos is None:
            raise KeyError(request_id)
        row = index.row(pos)
        where = index.raw.get(request_id)
    row.pop("has_raw", None)
    raw: dict[str, Any] | None = None
    if where is not None:
        at, size = where
        try:
            with (run_dir / RAW_FILE).open("rb") as fh:
                fh.seek(at)
                raw = json.loads(fh.read(size).decode("utf-8", errors="replace"))
        except (OSError, ValueError):
            raw = None
    guard = _guard(target)
    row["in_scope"] = guard.allows_url(row["url"]) if guard else None
    return {**row, "raw": raw}


__all__ = ["get_request", "list_traffic", "read_rows", "status_class", "url_of"]
