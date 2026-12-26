"""Coverage bar and run comparison (STEP 7D).

Coverage comes from Strix's own ledger: every agent records the surfaces it
reviewed with ``record_coverage`` and how each one closed. While a run is
live the ledger is ``<run dir>/.state/coverage.json``; when it ends, Strix
writes ``<run dir>/coverage.json`` with gaps and a completeness verdict.

The comparison puts finished runs of one target side by side (the testfire
benchmark: Mission vs Classic) on numbers both modes produce: duration,
cost, findings, verified findings, surfaces reviewed and endpoints seen.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import TYPE_CHECKING, Any

from senko.api.insights import open_findings, severity_counts
from strix.core.safe_url import split_url


if TYPE_CHECKING:
    from pathlib import Path


OUTCOMES = ("reported", "no_issue_found", "ruled_out", "not_applicable", "needs_follow_up")
OPEN_OUTCOMES = frozenset({"needs_follow_up"})
OUTCOME_LABELS = {
    "reported": "Finding reported",
    "no_issue_found": "No issue found",
    "ruled_out": "Ruled out",
    "not_applicable": "Not applicable",
    "needs_follow_up": "Still open",
}
_URLISH = re.compile(r"(https?://[^\s'\"<>]+|(?<![\w.])/[A-Za-z0-9._~%!$&'()*+,;=:@/-]*)")


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _entry(raw: dict[str, Any], *, final: bool) -> dict[str, Any]:
    outcome = str(raw.get("outcome") or "").lower()
    return {
        "surface": str(raw.get("surface") or ""),
        "risk_area": str(raw.get("risk_area") or ""),
        "outcome": outcome,
        "open": outcome in OPEN_OUTCOMES,
        "evidence": str(raw.get("evidence") or ""),
        "by": str(raw.get("recorded_by" if final else "agent_name") or ""),
        "at": str(raw.get("updated_at") or raw.get("recorded_at" if final else "created_at") or ""),
    }


def read_coverage(run_dir: Path | None) -> dict[str, Any]:
    """The run's coverage ledger: the final record if written, else the live one."""
    if run_dir is None:
        return {"ready": False, "final": False, "entries": [], **_summary([])}
    final_doc = _load(run_dir / "coverage.json")
    if isinstance(final_doc, dict) and isinstance(final_doc.get("entries"), list):
        entries = [_entry(e, final=True) for e in final_doc["entries"] if isinstance(e, dict)]
        completeness = final_doc.get("completeness") or {}
        raw_gaps = final_doc.get("gaps")
        gaps: list[Any] = raw_gaps if isinstance(raw_gaps, list) else []
        return {
            "ready": True,
            "final": True,
            "entries": entries,
            "gaps": [
                {k: str(g.get(k) or "") for k in ("kind", "surface", "risk_area", "detail")}
                for g in gaps
                if isinstance(g, dict)
            ],
            "complete": bool(completeness.get("complete")),
            "caveats": [str(c) for c in completeness.get("caveats") or []],
            **_summary(entries),
        }
    live = _load(run_dir / ".state" / "coverage.json")
    entries = (
        [_entry(e, final=False) for e in live.values() if isinstance(e, dict)]
        if isinstance(live, dict)
        else []
    )
    entries.sort(key=lambda e: e["at"])
    return {"ready": True, "final": False, "entries": entries, "gaps": [], **_summary(entries)}


def _summary(entries: list[dict[str, Any]]) -> dict[str, Any]:
    counts = dict.fromkeys(OUTCOMES, 0)
    for entry in entries:
        if entry["outcome"] in counts:
            counts[entry["outcome"]] += 1
    still_open = sum(counts[o] for o in OPEN_OUTCOMES)
    return {
        "outcomes": counts,
        "total": len(entries),
        "closed": len(entries) - still_open,
        "open": still_open,
        "risk_areas": len({e["risk_area"].lower() for e in entries if e["risk_area"]}),
    }


def _endpoint_key(text: str) -> str | None:
    """A normalized path for something that names an endpoint, else None."""
    match = _URLISH.search(text or "")
    if not match:
        return None
    value = match.group(1).rstrip(".,;:)")
    path = split_url(value).path if value.startswith(("http://", "https://")) else value
    return path.split("?")[0].split("#")[0].rstrip("/") or "/"


def endpoints_seen(
    coverage: dict[str, Any], findings: list[dict[str, Any]], mapped: list[str] | None = None
) -> int:
    """Distinct endpoint paths in the coverage ledger, the findings and the Grid.

    ``mapped`` are in-scope endpoint paths the team put on a mission's Grid
    (record_facts), which a Classic run has no equivalent of.
    """
    keys = {k for k in (_endpoint_key(m) for m in mapped or []) if k}
    for entry in coverage.get("entries") or []:
        key = _endpoint_key(str(entry.get("surface") or ""))
        if key:
            keys.add(key)
    for finding in findings:
        key = _endpoint_key(str(finding.get("endpoint") or ""))
        if key:
            keys.add(key)
    return len(keys)


def _seconds(start: Any, end: Any) -> int | None:
    try:
        began = datetime.fromisoformat(str(start))
        ended = datetime.fromisoformat(str(end))
    except ValueError:
        return None
    return max(0, int((ended - began).total_seconds()))


def compare_row(
    run: dict[str, Any], coverage: dict[str, Any], mapped: list[str] | None = None
) -> dict[str, Any]:
    """One run's numbers for the comparison table.

    With no coverage recorded, "still open" is unknown (None), not zero.
    """
    findings = run.get("findings") or []
    counted = open_findings(findings)
    return {
        "id": run["id"],
        "mode": run.get("mode") or "strix",
        "source_scope": run.get("source_scope") or "full",
        "status": run["status"],
        "model": run.get("model") or "",
        "started_at": run.get("started_at"),
        "ended_at": run.get("ended_at"),
        "duration_s": _seconds(run.get("started_at"), run.get("ended_at"))
        if run.get("started_at") and run.get("ended_at")
        else None,
        "max_turns": run.get("max_turns"),
        "cost_usd": run.get("cost_usd"),
        "findings": len(counted),
        "severity": severity_counts(findings),
        "verified": sum(1 for f in findings if f.get("verification") == "verified"),
        "false_positives": sum(1 for f in findings if f.get("verification") == "false_positive"),
        "surfaces": coverage["total"],
        "still_open": coverage["open"] if coverage["total"] else None,
        "risk_areas": coverage["risk_areas"],
        "endpoints": endpoints_seen(coverage, counted, mapped),
    }


__all__ = [
    "OUTCOMES",
    "OUTCOME_LABELS",
    "compare_row",
    "endpoints_seen",
    "read_coverage",
]
