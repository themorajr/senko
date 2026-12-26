"""Summaries for the tenant dashboard, tenant list and target list."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import Any

from senko.api.findings import finding_key, is_closed


SEVERITIES = ("critical", "high", "medium", "low", "info")
ACTIVE = ("queued", "running", "stopping", "pausing", "paused")
_RANK = {s: i for i, s in enumerate(SEVERITIES)}


def severity_of(finding: dict[str, Any]) -> str:
    sev = str(finding.get("severity") or "info").lower()
    return sev if sev in _RANK else "info"


def open_findings(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Findings that count: not a Sentinel false positive (STEP 7C-2) and not closed
    by the operator (fixed, accepted risk, false positive; STEP 8)."""
    return [f for f in findings if not is_closed(f)]


def severity_counts(findings: list[dict[str, Any]]) -> dict[str, int]:
    counts = dict.fromkeys(SEVERITIES, 0)
    for f in open_findings(findings):
        counts[severity_of(f)] += 1
    return counts


def with_kept_findings(run: dict[str, Any], runs: list[dict[str, Any]]) -> dict[str, Any]:
    """A changed-files run together with the findings of the runs that it builds on.

    Such a run reviews only the changed files and does not report known findings again,
    so its own list is not the target's posture. Kept findings carry the ``run_id`` they
    came from. ``runs``: the target's runs, newest first.
    """
    if run.get("source_scope") != "changed":
        return run
    baseline = run.get("baseline_run_id")
    findings = list(run["findings"])
    seen = {f.get("fkey") or finding_key(f) for f in findings}
    older = runs[runs.index(run) + 1 :]
    for earlier in older:
        if earlier["status"] in ACTIVE:
            continue
        for finding in earlier["findings"]:
            key = finding.get("fkey") or finding_key(finding)
            if key not in seen:
                seen.add(key)
                findings.append({**finding, "run_id": earlier["id"]})
        if earlier["id"] == baseline:
            if earlier.get("source_scope") != "changed":
                break
            baseline = earlier.get("baseline_run_id")
    return {**run, "findings": findings}


def current_run(runs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The run that reflects a target's current posture.

    Runs come newest first. The newest finished run wins, unless a newer
    active run has already reported more findings. A changed-files run comes with the
    findings it keeps from earlier runs.
    """
    # On-demand Sentinel runs (mode "verify") check one finding of an earlier run;
    # their results land in that run, so they never stand for the target's posture.
    runs = [r for r in runs if r.get("mode") != "verify"]
    finished = next((r for r in runs if r["status"] not in ACTIVE), None)
    active = next((r for r in runs if r["status"] in ACTIVE), None)
    if finished is not None:
        finished = with_kept_findings(finished, runs)
    if active is not None:
        active = with_kept_findings(active, runs)
    if active is None:
        return finished
    if finished is None:
        return active
    newer_and_richer = bool(active["findings"]) and len(active["findings"]) >= len(
        finished["findings"]
    )
    return active if newer_and_richer else finished


def _parse_day(value: Any) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace(" UTC", "+00:00").replace("Z", "+00:00")).date()
    except ValueError:
        try:
            return datetime.strptime(text[:10], "%Y-%m-%d").replace(tzinfo=UTC).date()
        except ValueError:
            return None


def _paused(runs: list[dict[str, Any]]) -> bool:
    """True when the target has active runs and every one of them is paused."""
    active = [r["status"] for r in runs if r["status"] in ACTIVE]
    return bool(active) and all(status == "paused" for status in active)


def target_summary(target: dict[str, Any], runs: list[dict[str, Any]]) -> dict[str, Any]:
    latest = runs[0] if runs else None
    current = current_run(runs)
    findings = current["findings"] if current else []
    return {
        **target,
        "run_count": len(runs),
        "active": any(r["status"] in ACTIVE for r in runs),
        "paused": _paused(runs),
        "last_run": _run_brief(latest) if latest else None,
        "severity": severity_counts(findings),
        "finding_count": len(open_findings(findings)),
    }


def _run_brief(run: dict[str, Any]) -> dict[str, Any]:
    return {k: run.get(k) for k in ("id", "status", "created_at", "started_at", "ended_at")} | {
        "finding_count": len(run.get("findings") or [])
    }


def tenant_summary(
    tenant: dict[str, Any], targets: list[dict[str, Any]], runs: list[dict[str, Any]]
) -> dict[str, Any]:
    by_target = _group(runs)
    totals = dict.fromkeys(SEVERITIES, 0)
    for target in targets:
        cur = current_run(by_target.get(target["id"], []))
        for sev, n in severity_counts(cur["findings"] if cur else []).items():
            totals[sev] += n
    return {
        **tenant,
        "target_count": len(targets),
        "run_count": len(runs),
        "active_runs": sum(r["status"] in ACTIVE for r in runs),
        "paused_runs": sum(r["status"] == "paused" for r in runs),
        "severity": totals,
        "finding_count": sum(totals.values()),
        "last_activity": max((r["created_at"] for r in runs), default=None),
    }


def _group(runs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for run in runs:
        out.setdefault(run["target_id"], []).append(run)
    return out


def tenant_dashboard(
    tenant: dict[str, Any],
    targets: list[dict[str, Any]],
    runs: list[dict[str, Any]],
    *,
    days: int = 30,
    today: date | None = None,
) -> dict[str, Any]:
    by_target = _group(runs)
    names = {t["id"]: t["name"] for t in targets}
    summaries = [target_summary(t, by_target.get(t["id"], [])) for t in targets]

    end = today or datetime.now(UTC).date()
    start = end - timedelta(days=days - 1)
    found_per_day: Counter[tuple[date, str]] = Counter()
    runs_per_day: Counter[date] = Counter()
    recent_findings: list[dict[str, Any]] = []
    for run in runs:
        run_day = _parse_day(run["created_at"])
        if run_day and run_day >= start:
            runs_per_day[run_day] += 1
        for finding in open_findings(run["findings"]):
            day = _parse_day(finding.get("timestamp")) or _parse_day(run["ended_at"]) or run_day
            if day and start <= day <= end:
                found_per_day[day, severity_of(finding)] += 1
            recent_findings.append(
                {
                    **finding,
                    "severity": severity_of(finding),
                    "run_id": run["id"],
                    "target_id": run["target_id"],
                    "target_name": names.get(run["target_id"], ""),
                }
            )
    recent_findings.sort(key=lambda f: str(f.get("timestamp") or ""), reverse=True)

    timeline = []
    for i in range(days):
        day = start + timedelta(days=i)
        row: dict[str, Any] = {"date": day.isoformat(), "runs": runs_per_day.get(day, 0)}
        row.update({sev: found_per_day.get((day, sev), 0) for sev in SEVERITIES})
        timeline.append(row)

    ranked = sorted(
        summaries,
        key=lambda s: tuple(-s["severity"][sev] for sev in SEVERITIES),
    )
    status_counts = Counter(r["status"] for r in runs)
    summary = tenant_summary(tenant, targets, runs)
    return {
        "tenant": summary,
        "severity": summary["severity"],
        "targets_by_risk": [
            {"id": s["id"], "name": s["name"], "severity": s["severity"]}
            for s in ranked
            if s["finding_count"]
        ][:8],
        "never_scanned": sum(1 for s in summaries if not s["run_count"]),
        "run_status": dict(status_counts),
        "timeline": timeline,
        "recent_findings": recent_findings[:10],
        "recent_runs": [
            {**_run_brief(r), "target_id": r["target_id"], "target_name": names.get(r["target_id"])}
            for r in runs[:8]
        ],
    }
