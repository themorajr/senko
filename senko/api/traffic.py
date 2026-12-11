"""Traffic page (STEP 8): the HTTP requests a run's agents sent.

The engine copies the sandbox proxy history into ``<run dir>/traffic.jsonl`` and
``traffic_raw.jsonl`` while it runs (``strix/core/traffic_log.py``). This module
reads, filters and summarises it. Each request is marked in or out of the
target's scope (the target's own guard template), so out-of-scope calls stand out.
"""

from __future__ import annotations

import json
from collections import Counter
from typing import TYPE_CHECKING, Any

from strix.core.scope_guard import ScopeGuard
from strix.core.traffic_log import INDEX_FILE, RAW_FILE


if TYPE_CHECKING:
    from pathlib import Path


PAGE_LIMIT = 500
_STATUS_CLASSES = ("1xx", "2xx", "3xx", "4xx", "5xx", "none")


def _guard(target: dict[str, Any]) -> ScopeGuard | None:
    if not target.get("scope"):
        return None
    try:
        return ScopeGuard.from_config(
            {
                "template": target.get("guard_template") or "strict",
                "scope": target.get("scope") or [],
                "exclude": target.get("exclude") or [],
            }
        )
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


def status_class(status: Any) -> str:
    try:
        code = int(status)
    except (TypeError, ValueError):
        return "none"
    return f"{code // 100}xx" if 100 <= code < 600 else "none"


def read_rows(run_dir: Path | None) -> list[dict[str, Any]]:
    if run_dir is None:
        return []
    path = run_dir / INDEX_FILE
    if not path.is_file():
        return []
    rows = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            try:
                row = json.loads(line)
            except ValueError:
                continue  # a line being written right now
            if isinstance(row, dict) and row.get("id"):
                rows.append(row)
    return rows


def _matches(row: dict[str, Any], q: str, method: str, status: str, scope: str) -> bool:
    if method and str(row.get("method") or "").upper() != method:
        return False
    if status and row["status_class"] != status:
        return False
    if scope == "in" and row.get("in_scope") is False:
        return False
    if scope == "out" and row.get("in_scope") is not False:
        return False
    return not q or q in row["url"].lower()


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
    guard = _guard(target)
    rows = read_rows(run_dir)
    for row in rows:
        row["url"] = url_of(row)
        row["status_class"] = status_class(row.get("status"))
        row["in_scope"] = guard.allows_url(row["url"]) if guard else None
        row["has_raw"] = "raw_at" in row
        row.pop("raw_at", None)
        row.pop("raw_len", None)
    hosts = Counter(str(r.get("host") or "") for r in rows)
    summary = {
        "total": len(rows),
        "out_of_scope": sum(r["in_scope"] is False for r in rows),
        "methods": dict(Counter(str(r.get("method") or "") for r in rows).most_common()),
        "status": {c: sum(r["status_class"] == c for r in rows) for c in _STATUS_CLASSES},
        "hosts": [{"host": h, "count": n} for h, n in hosts.most_common(20)],
    }
    wanted = [
        r
        for r in reversed(rows)
        if _matches(r, q.strip().lower(), method.strip().upper(), status.strip(), scope)
    ]
    limit = max(1, min(limit, PAGE_LIMIT))
    offset = max(0, offset)
    return {
        "ready": run_dir is not None and (run_dir / INDEX_FILE).is_file(),
        "summary": summary,
        "matched": len(wanted),
        "offset": offset,
        "requests": wanted[offset : offset + limit],
    }


def get_request(run_dir: Path | None, target: dict[str, Any], request_id: str) -> dict[str, Any]:
    """One request with its raw request/response (``None`` when not recorded)."""
    for row in read_rows(run_dir):
        if row.get("id") != request_id:
            continue
        raw: dict[str, Any] | None = None
        at, size = row.pop("raw_at", None), row.pop("raw_len", None)
        if run_dir is not None and isinstance(at, int) and isinstance(size, int):
            try:
                with (run_dir / RAW_FILE).open("rb") as fh:
                    fh.seek(at)
                    raw = json.loads(fh.read(size).decode("utf-8", errors="replace"))
            except (OSError, ValueError):
                raw = None
        guard = _guard(target)
        url = url_of(row)
        return {
            **row,
            "url": url,
            "status_class": status_class(row.get("status")),
            "in_scope": guard.allows_url(url) if guard else None,
            "raw": raw,
        }
    raise KeyError(request_id)


__all__ = ["get_request", "list_traffic", "read_rows", "url_of"]
