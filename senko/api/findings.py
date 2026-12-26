"""Finding status and CSV export (STEP 8).

A finding is reported per run. The operator tracks it per *target* across runs:
the same issue found again by a retest keeps its status.

Fingerprint (v0.9.0e): findings are matched by *what* is wrong and *where*: the
weakness class (CWE, else keywords of the title, mapped to one name so "CWE-89" and
"SQL injection" agree) + host + route (ids folded to ``{id}``, no query string) +
parameter. Two reports with different titles on the same spot are one finding. The
STEP 8 key (title + method + path) is kept as ``legacy_key``: a status saved under
it still applies until the operator changes it (then it is saved under the new key).

Statuses: open (default), retest (fix claimed, waiting for a new run), fixed,
accepted_risk and false_positive. Fixed, accepted risk and false positive are
"closed" and no longer count in the posture or the dashboards.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from typing import Any

from senko.api.board import norm_endpoint, vuln_class
from strix.core.safe_url import split_url


STATUSES = ("open", "retest", "fixed", "accepted_risk", "false_positive")
STATUS_LABELS = {
    "open": "Open",
    "retest": "Retest",
    "fixed": "Fixed",
    "accepted_risk": "Accepted risk",
    "false_positive": "False positive",
}
CLOSED = frozenset({"fixed", "accepted_risk", "false_positive"})
_SEVERITY_RANK = {s: i for i, s in enumerate(("critical", "high", "medium", "low", "info"))}
_WORDS = re.compile(r"[^a-z0-9]+")


def _path(endpoint: Any) -> str:
    text = str(endpoint or "").strip()
    if not text:
        return ""
    if "://" in text:
        text = split_url(text).path or "/"
    text = text.split("?", 1)[0].split("#", 1)[0]
    return text.rstrip("/").lower() or "/"


# CWE numbers folded into the keyword classes of ``board.vuln_class``.
_CWE_CLASS = {
    "89": "sqli",
    "564": "sqli",
    "79": "xss",
    "80": "xss",
    "918": "ssrf",
    "639": "idor",
    "352": "csrf",
    "77": "rce",
    "78": "rce",
    "94": "rce",
    "22": "lfi",
    "23": "lfi",
    "98": "lfi",
    "611": "xxe",
    "1336": "ssti",
    "601": "open_redirect",
    "287": "auth_bypass",
    "288": "auth_bypass",
    "200": "info_disclosure",
}
_CWE_NUM = re.compile(r"(?:cwe[-_ ]?)?(\d{1,5})", re.IGNORECASE)


def weakness_class(finding: dict[str, Any]) -> str:
    """One name per kind of weakness: mapped CWE, else title keywords, else ``cwe-N``."""
    match = _CWE_NUM.fullmatch(str(finding.get("cwe") or "").strip())
    if match and match.group(1) in _CWE_CLASS:
        return _CWE_CLASS[match.group(1)]
    by_title = vuln_class(finding.get("title"))
    if by_title in _CWE_CLASS.values() or not match:
        return by_title
    return f"cwe-{match.group(1)}"


def _where(finding: dict[str, Any]) -> str:
    endpoint = str(finding.get("endpoint") or "").strip()
    route = norm_endpoint(endpoint)
    if "://" in endpoint or not route:
        return route
    # A bare path: take the host from the report's target URL.
    host = norm_endpoint(finding.get("target")).split("/", 1)[0]
    path = norm_endpoint("/" + endpoint.lstrip("/")) if endpoint else ""
    return f"{host}/{path}".strip("/") if host else path


def finding_key(finding: dict[str, Any]) -> str:
    """Fingerprint of a finding within one target (16 hex chars): class+host+route+param."""
    where = _where(finding)
    if not where:
        locations = finding.get("code_locations") or []
        first = locations[0] if locations and isinstance(locations[0], dict) else {}
        where = f"code:{str(first.get('file') or '').lower()}" if first else ""
    if not where:
        return legacy_key(finding)
    param = str(finding.get("parameter") or "").strip().lower()
    raw = f"{weakness_class(finding)}|{where}|{param}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def legacy_key(finding: dict[str, Any]) -> str:
    """The STEP 8 key: normalised title + method + endpoint path."""
    title = _WORDS.sub(" ", str(finding.get("title") or "").lower()).strip()
    method = str(finding.get("method") or "").upper().strip()
    raw = f"{title}|{method}|{_path(finding.get('endpoint'))}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def effective_status(finding: dict[str, Any]) -> str:
    """The status to count with: a Sentinel false positive counts as closed too."""
    status = str(finding.get("status") or "open")
    if status == "open" and finding.get("verification") == "false_positive":
        return "false_positive"
    return status


def is_closed(finding: dict[str, Any]) -> bool:
    return effective_status(finding) in CLOSED


def annotate_runs(
    runs: list[dict[str, Any]], states: dict[tuple[str, str], dict[str, Any]]
) -> list[dict[str, Any]]:
    """Add ``fkey``, ``status`` and ``status_note`` to every cached finding (in place)."""
    for run in runs:
        for finding in run.get("findings") or []:
            key = finding_key(finding)
            state = states.get((run["target_id"], key)) or states.get(
                (run["target_id"], legacy_key(finding))
            )
            finding["fkey"] = key
            finding["status"] = state["status"] if state else "open"
            finding["status_note"] = state["note"] if state else ""
            finding["status_at"] = state["updated_at"] if state else None
    return runs


def _score(value: Any) -> float:
    try:
        score = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return score if 0 <= score <= 10 else 0.0  # also drops NaN, which breaks sorting


def _reported(run: dict[str, Any], fkey: str) -> bool:
    return any((f.get("fkey") or finding_key(f)) == fkey for f in run["findings"])


def register(runs: list[dict[str, Any]], active: tuple[str, ...]) -> list[dict[str, Any]]:
    """Every distinct finding of one target over all its runs (runs newest first).

    Each entry is the newest report of the finding, plus ``first_seen``,
    ``last_seen``, ``seen_in`` (runs), ``run_id`` and, for a finding marked
    retest, ``retest_result``: "reproduced" / "not_reproduced" once a run that
    finished after the mark did / did not report it again.
    """
    out: dict[str, dict[str, Any]] = {}
    for run in runs:
        when = run.get("ended_at") or run.get("started_at") or run.get("created_at")
        for finding in run.get("findings") or []:
            key = finding.get("fkey") or finding_key(finding)
            entry = out.get(key)
            if entry is None:
                entry = out[key] = {
                    **finding,
                    "fkey": key,
                    "run_id": run["id"],
                    "last_seen": when,
                    "first_seen": when,
                    "seen_in": 0,
                }
            entry["seen_in"] += 1
            if when and str(when) < str(entry["first_seen"] or when):
                entry["first_seen"] = when
            if when and str(when) > str(entry["last_seen"] or ""):
                entry["last_seen"] = when
    # An on-demand Sentinel run (mode "verify") checks one finding; it is no retest.
    finished = [
        r
        for r in runs
        if r.get("status") not in active and r.get("ended_at") and r.get("mode") != "verify"
    ]
    for entry in out.values():
        if entry.get("status") != "retest" or not entry.get("status_at"):
            continue
        later = [r for r in finished if str(r["ended_at"]) > str(entry["status_at"])]
        # A changed-files run is told not to report known findings again: silence proves nothing.
        later = [
            r for r in later if r.get("source_scope") != "changed" or _reported(r, entry["fkey"])
        ]
        if later:
            newest = later[0]
            found = _reported(newest, entry["fkey"])
            entry["retest_result"] = "reproduced" if found else "not_reproduced"
            entry["retest_run_id"] = newest["id"]
    return sorted(
        out.values(),
        key=lambda f: (
            is_closed(f),
            _SEVERITY_RANK.get(str(f.get("severity") or "info"), 9),
            -_score(f.get("cvss")),
        ),
    )


CSV_COLUMNS = (
    "tenant",
    "target",
    "key",
    "title",
    "severity",
    "cvss",
    "status",
    "status_note",
    "verification",
    "method",
    "endpoint",
    "first_seen",
    "last_seen",
    "seen_in_runs",
    "run_id",
    "finding_id",
)


def _cell(value: Any) -> str:
    """CSV cell, neutralised against spreadsheet formula injection."""
    text = "" if value is None else str(value)
    if text[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def to_csv(rows: list[dict[str, Any]]) -> str:
    """``rows``: register entries with ``tenant_name`` and ``target_name`` added."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(CSV_COLUMNS)
    for f in rows:
        writer.writerow(
            [
                _cell(v)
                for v in (
                    f.get("tenant_name"),
                    f.get("target_name"),
                    f.get("fkey"),
                    f.get("title"),
                    f.get("severity"),
                    f.get("cvss"),
                    STATUS_LABELS.get(effective_status(f), f.get("status")),
                    f.get("status_note"),
                    f.get("verification"),
                    f.get("method"),
                    f.get("endpoint"),
                    f.get("first_seen"),
                    f.get("last_seen"),
                    f.get("seen_in"),
                    f.get("run_id"),
                    f.get("id"),
                )
            ]
        )
    # Excel opens UTF-8 CSV correctly only with a byte order mark (Thai titles).
    return "﻿" + buf.getvalue()


__all__ = [
    "CLOSED",
    "STATUSES",
    "STATUS_LABELS",
    "annotate_runs",
    "effective_status",
    "finding_key",
    "is_closed",
    "legacy_key",
    "register",
    "to_csv",
    "weakness_class",
]
