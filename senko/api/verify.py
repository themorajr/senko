"""On-demand Sentinel (v0.9.0a): verify one Grid finding after its mission.

A mission can end (goal reached, out of turns) with findings nobody verified: leads
a Striker suspected but did not prove, or filed reports Nexus never sent a Sentinel
for. The operator picks one on the Grid; Senko starts a small *verify run* (mode
``verify``) whose only agent is a Sentinel (engine ``strix/tools/blackboard/sentinel.py``).

The verify run's brief comes from this module: the finding, the filed report if
there is one, what the Striker that found it did (its task, the tool calls that led
to the finding, its Relay) and the Grid's facts and traffic for that endpoint. The
run's Blackboard token belongs to a ``verify`` task on the original run's Grid, so the
Sentinel's facts, searches and verdict all land there.
"""

from __future__ import annotations

import contextlib
import json
import re
from typing import TYPE_CHECKING, Any

from senko.api.board import norm_endpoint
from senko.api.traffic import read_rows, url_of
from strix.core.paths import runtime_state_dir
from strix.interface.viewer.transcript import build_run_state, read_vulnerabilities


if TYPE_CHECKING:
    from pathlib import Path

    from senko.api.board import Board


VERIFY_MODE = "verify"
VERIFY_TURNS = 80  # a Sentinel checks one finding; it needs far fewer turns than a mission
VERIFIABLE = ("suspected", "reported")  # Grid statuses with a Verify button
BRIEF_FILE = "sentinel_brief.md"
TRAIL_CALLS = 25  # the Striker's last tool calls up to the finding
ARG_CHARS = 400
RESULT_CHARS = 700
MAX_FACTS = 25
MAX_TRAFFIC = 8
LEAD_TOOLS = ("record_lead", "create_vulnerability_report")
QUEUE_REASON = "queue"  # pause_reason of a verify run waiting for the target to be free
# v0.9.0c: a mission run's Sentinel works inside the original run (resumed if it ended).
BRIEF_DIR = "sentinel_briefs"  # <workdir>/sentinel_briefs/<finding id>.md, read at spawn
BRIEF_DIR_ENV = "SENKO_SENTINEL_BRIEFS"
NOTE_FILE = "resume_note.md"  # Nexus's order when an ended run is resumed for a Sentinel
NOTE_ENV = "SENKO_RESUME_NOTE_FILE"


def _clip(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    text = (text or "").strip()
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _path(value: Any) -> str:
    """Route of an endpoint without host: ``/bank/login``."""
    key = norm_endpoint(value)
    return "/" + key.split("/", 1)[1] if "/" in key else ""


def _words(text: Any) -> set[str]:
    return set(re.findall(r"[a-z0-9]{3,}", str(text or "").lower()))


# -- the finding and its report ---------------------------------------------------------


def report_ids(finding: dict[str, Any]) -> list[str]:
    """Engine report ids (``vuln-0001``) of a filed finding."""
    refs = str(finding.get("report_ref") or "").split()
    return [r.rpartition(":")[2] for r in refs if r]


def filed_reports(finding: dict[str, Any], run_dirs: list[Path]) -> list[dict[str, Any]]:
    ids = set(report_ids(finding))
    if not ids:
        return []
    return [
        vuln
        for run_dir in run_dirs
        for vuln in read_vulnerabilities(run_dir)
        if isinstance(vuln, dict) and str(vuln.get("id")) in ids
    ]


# -- what the original Striker did ------------------------------------------------------


def _matches_finding(args: dict[str, Any], finding: dict[str, Any]) -> int:
    """How well a record_lead / report call matches the finding (0 = not at all)."""
    score = 0
    path = _path(finding.get("endpoint"))
    if path and path == _path(args.get("endpoint") or args.get("target")):
        score += 2
    param = str(finding.get("parameter") or "").lower()
    if param and param == str(args.get("parameter") or "").lower():
        score += 1
    title = _words(finding.get("title"))
    if title and len(title & _words(args.get("title"))) >= max(1, len(title) // 2):
        score += 2
    return score


def find_striker(  # noqa: PLR0912 - one pass over the run's tool calls
    run_dir: Path, finding: dict[str, Any], reports: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """The agent that recorded or filed the finding, with its trail of tool calls."""
    try:
        state = build_run_state(run_dir)
    except Exception:  # noqa: BLE001 - a half-written run dir must not break the request
        return None
    names = {a["id"]: a.get("name") or a["id"] for a in state.get("agents", [])}
    events = [e for e in state.get("events", []) if e.get("type") == "tool"]
    agent_id: str | None = None
    found_at: int | None = None
    for report in reports:
        aid = str(report.get("agent_id") or "")
        if aid in names:
            agent_id = aid
            break
    best = 0
    for idx, event in enumerate(events):
        data = event.get("data") or {}
        if data.get("tool_name") not in LEAD_TOOLS:
            continue
        if agent_id is not None and str(event.get("agent_id")) != agent_id:
            continue
        raw = data.get("args")
        score = _matches_finding(raw if isinstance(raw, dict) else {}, finding)
        if score > best:
            best, found_at = score, idx
    if found_at is not None:
        agent_id = str(events[found_at].get("agent_id"))
    if agent_id is None:
        return None
    own = [i for i, e in enumerate(events) if str(e.get("agent_id")) == agent_id]
    if found_at is not None:
        own = [i for i in own if i <= found_at]
    trail: list[str] = []
    for i in own[-TRAIL_CALLS:]:
        data = events[i].get("data") or {}
        line = f"- {data.get('tool_name')} {_clip(data.get('args') or {}, ARG_CHARS)}"
        if data.get("result") is not None:
            line += f"\n  -> {_clip(data['result'], RESULT_CHARS)}"
        trail.append(line)
    relay = ""
    for event in events:
        data = event.get("data") or {}
        if str(event.get("agent_id")) == agent_id and data.get("tool_name") in (
            "agent_finish",
            "finish_task",
            "finish_scan",
        ):
            raw = data.get("args")
            args = raw if isinstance(raw, dict) else {}
            relay = _clip(args.get("result_summary") or args.get("summary") or args, 3000)
    task = ""
    with contextlib.suppress(OSError, ValueError, AttributeError):
        raw = json.loads((runtime_state_dir(run_dir) / "agents.json").read_text(encoding="utf-8"))
        task = _clip(((raw.get("metadata") or {}).get(agent_id) or {}).get("task") or "", 2500)
    return {
        "agent_id": agent_id,
        "agent_name": names.get(agent_id, agent_id),
        "task": task,
        "trail": trail,
        "relay": relay,
    }


# -- facts and traffic ------------------------------------------------------------------


def related_facts(board: Board, run_id: str, finding: dict[str, Any]) -> list[str]:
    path = _path(finding.get("endpoint"))
    out: list[str] = []
    for fact in board.facts(run_id):
        value = str(fact.get("value") or "")
        if fact.get("kind") in ("auth", "account", "credential", "tech") or (
            path and path in value
        ):
            detail = f" ({_clip(fact['detail'], 200)})" if fact.get("detail") else ""
            out.append(f"- [{fact.get('kind')}] {_clip(value, 300)}{detail}")
        if len(out) >= MAX_FACTS:
            break
    return out


def related_traffic(run_dir: Path | None, finding: dict[str, Any]) -> list[str]:
    path = _path(finding.get("endpoint"))
    if not path or run_dir is None:
        return []
    rows = [r for r in read_rows(run_dir) if str(r.get("path") or "").lower().startswith(path)]
    return [
        f"- {r.get('method') or 'GET'} {url_of(r)} -> {r.get('status') or '?'}"
        for r in rows[-MAX_TRAFFIC:]
    ]


# -- the brief --------------------------------------------------------------------------


def build_brief(  # noqa: PLR0912 - one section per kind of evidence
    board: Board,
    parent: dict[str, Any],
    finding: dict[str, Any],
    run_dirs: list[Path],
    *,
    in_run: bool = False,
) -> str:
    """The Sentinel's brief: the finding and everything the mission knew about it.

    ``in_run``: for a Verifier that Nexus spawns inside the original run (v0.9.0c);
    otherwise for an on-demand Sentinel run of its own (v0.9.0a, blackboard runs).
    """
    reports = filed_reports(finding, run_dirs)
    filed = finding.get("status") != "suspected" or bool(reports)
    where = " ".join(x for x in (finding.get("method"), finding.get("endpoint")) if x)
    lines = [
        "## The finding to verify",
        f"- Grid finding id: {finding.get('id')}",
        f"- Title: {finding.get('title')}",
        f"- Class: {finding.get('vuln_class')} · severity guess: {finding.get('severity')}",
        f"- Where: {where or '?'}",
    ]
    if finding.get("parameter"):
        lines.append(f"- Parameter: {finding['parameter']}")
    lines.append(
        "- Status on the Grid: "
        + (
            f"FILED (report {', '.join(report_ids(finding)) or '?'}); do not file it again"
            if filed
            else "SUSPECTED (a lead, never filed); file it if you verify it"
        )
    )
    if finding.get("summary"):
        lines += ["", "### What the Striker saw", _clip(finding["summary"], 3000)]
    for report in reports[:2]:
        lines += ["", f"### Filed report {report.get('id')}: {report.get('title')}"]
        for key in ("description", "impact", "technical_analysis", "poc_description"):
            if report.get(key):
                lines.append(f"**{key.replace('_', ' ').title()}:** {_clip(report[key], 2500)}")
        if report.get("poc_script_code"):
            lines += ["**PoC:**", "```", _clip(report["poc_script_code"], 3000), "```"]
    striker = None
    for run_dir in run_dirs:
        striker = find_striker(run_dir, finding, reports)
        if striker:
            break
    if striker:
        lines += ["", f"## What the original agent ({striker['agent_name']}) did"]
        if striker["task"]:
            lines += ["### Its task", striker["task"]]
        if striker["trail"]:
            lines += [
                "### Its tool calls up to the finding (oldest first, trimmed)",
                *striker["trail"],
            ]
        if striker["relay"]:
            lines += ["### Its Relay (what it reported when it finished)", striker["relay"]]
    else:
        lines += ["", "## What the original agent did", "Not found in the logs; start from above."]
    facts = related_facts(board, parent["id"], finding)
    if facts:
        lines += ["", "## Facts on the Grid (auth, accounts, tech, this endpoint)", *facts]
    traffic: list[str] = []
    for run_dir in run_dirs:
        traffic += related_traffic(run_dir, finding)
    if traffic:
        lines += ["", "## Requests the mission sent to this endpoint", *traffic[-MAX_TRAFFIC:]]
    job = (
        "Reproduce this finding yourself with a Safe PoC, then call verify_finding with "
        f"finding_id {finding.get('id')} (and the report id if it was filed, or the id of the "
        "report you filed), then agent_finish."
        if in_run
        else "Reproduce this finding yourself with a Safe PoC, then call sentinel_verdict."
    )
    lines += [
        "",
        "## Your job",
        job + " search_blackboard searches this mission's facts, findings and logs.",
    ]
    return "\n".join(lines) + "\n"


RETEST_PREFIX = "retest:"  # runs.verify_finding_id of a retest run = "retest:<finding key>"
RETEST_OUTCOMES = {"still_present": "open", "fixed": "fixed", "inconclusive": "retest"}


def retest_key(run: dict[str, Any]) -> str | None:
    """The finding key a retest run checks (v0.9.0h), or None for other runs."""
    value = str(run.get("verify_finding_id") or "")
    return value[len(RETEST_PREFIX) :] or None if value.startswith(RETEST_PREFIX) else None


def retest_brief(finding: dict[str, Any], evidence: list[dict[str, Any]]) -> str:
    """The retest Sentinel's brief: the finding as reported, and its saved proof."""
    where = " ".join(x for x in (finding.get("method"), finding.get("endpoint")) if x)
    lines = [
        "## The finding to retest",
        f"- Title: {finding.get('title')}",
        f"- Severity: {finding.get('severity')} · CWE: {finding.get('cwe') or '?'}",
        f"- Where: {where or '?'}",
    ]
    if finding.get("parameter"):
        lines.append(f"- Parameter: {finding['parameter']}")
    lines.append(
        f"- First seen {finding.get('first_seen') or '?'}, last seen "
        f"{finding.get('last_seen') or '?'}, in {finding.get('seen_in') or 1} run(s)"
    )
    if finding.get("status_note"):
        lines.append(f"- Operator note: {_clip(finding['status_note'], 500)}")
    for key in ("description", "impact", "technical_analysis", "poc_description"):
        if finding.get(key):
            lines += ["", f"### {key.replace('_', ' ').title()}", _clip(finding[key], 2500)]
    if finding.get("poc_script_code"):
        lines += ["", "### PoC", "```", _clip(finding["poc_script_code"], 3000), "```"]
    shown = [e for e in evidence if not e.get("missing")][:4]
    if shown:
        lines += ["", "## The saved proof (requests and responses, trimmed)"]
        for row in shown:
            lines += [
                "",
                f"### {row.get('role')}: {row.get('method') or ''} {row.get('url') or ''}"
                f" -> {row.get('status') or '?'} ({row.get('created_at')})",
                "```http",
                _clip(row.get("request") or "", 2000),
                "```",
                "```http",
                _clip(row.get("response") or "", 2000),
                "```",
            ]
    else:
        lines += ["", "## The saved proof", "None saved; work from the report above."]
    lines += [
        "",
        "## Your job",
        "Retest it with a Safe PoC (and the obvious variants), then call retest_verdict.",
    ]
    return "\n".join(lines) + "\n"


def nexus_order(findings: list[dict[str, Any]]) -> str:
    """What Nexus is told when the operator sends Sentinels into its run (v0.9.0c)."""
    rows = [
        f"- Grid finding {f['id']}: {f.get('title')} ({f.get('severity')}, "
        f"{f.get('status')}) at {' '.join(x for x in (f.get('method'), f.get('endpoint')) if x)}"
        for f in findings
    ]
    return (
        "[Operator request] Verify these Grid findings with a Sentinel, even though the "
        "mission's work is done:\n"
        + "\n".join(rows)
        + "\n\nFor each finding, one at a time: spawn a Verifier with create_agent (name it "
        '"Verifier <short title>") and put its Grid finding id in the task, e.g. "Verify '
        'Grid finding fnd_...". Senko attaches the full brief (what the original Striker did, '
        "facts, traffic) for you. Use wait_for_agents between them. Do not start a Planner "
        "or Strikers and do no other testing for this request. Reports a Verifier files "
        "while verifying are already verified: do not send another Verifier for them. When "
        "every verdict is in, end with finish_scan. It replaces your earlier final report, "
        "so give the whole report again with the verdicts worked in (a false positive "
        "leaves the findings; a verified lead joins them)."
    )


__all__ = [
    "BRIEF_DIR",
    "BRIEF_DIR_ENV",
    "BRIEF_FILE",
    "NOTE_ENV",
    "NOTE_FILE",
    "QUEUE_REASON",
    "RETEST_OUTCOMES",
    "RETEST_PREFIX",
    "VERIFIABLE",
    "VERIFY_MODE",
    "VERIFY_TURNS",
    "build_brief",
    "filed_reports",
    "find_striker",
    "nexus_order",
    "retest_brief",
    "retest_key",
]
