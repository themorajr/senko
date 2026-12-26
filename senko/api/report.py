"""Report export (STEP 9): one target or a whole tenant, as Markdown or HTML.

The Markdown is the source; the HTML is the same document rendered with
markdown-it (raw HTML in agent text is escaped, never passed through) inside a
self-contained page in the Senko theme that also prints cleanly.

A report covers the target's finding register (every distinct finding over all
runs, with the operator's status), the full write-up of each finding that is
still open, the closed ones in short, the run history and the latest engine
summary. Mission roles appear under their display names (Nexus, Cortex,
Strikers, Sentinel, Grid, Relay). Secrets are masked by the caller.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from markdown_it import MarkdownIt

from senko.api.findings import STATUS_LABELS, effective_status, is_closed
from senko.api.names import GRID, RELAY, ROLE_LABELS


SEVERITIES = ("critical", "high", "medium", "low", "info")
FORMATS = ("md", "html")
_SEV_COLORS = {
    "critical": "#ff4d6d",
    "high": "#ff8a3d",
    "medium": "#f5c542",
    "low": "#1fb6ff",
    "info": "#64748b",
}
_SECTIONS = (
    ("description", "Description"),
    ("impact", "Impact"),
    ("technical_analysis", "Technical analysis"),
    ("poc_description", "Proof of concept"),
    ("poc_script_code", "PoC script"),
    ("evidence", "Observed evidence"),
    ("counterevidence", "Counterevidence considered"),
    ("confidence_rationale", "Why this confidence"),
    ("remediation_steps", "Remediation"),
)
_BASIS = {"live": "Live (recorded traffic)", "static": "Static (source code)"}
_VERIFY = {"verified": "Verified by Sentinel", "false_positive": "False positive (Sentinel)"}
_MODES = {"mission": "Mission (team)", "strix": "Classic", "blackboard": "Blackboard (retired)"}


@dataclass
class TargetReport:
    """Everything one target contributes to a report (already masked)."""

    target: dict[str, Any]
    tenant: dict[str, Any]
    runs: list[dict[str, Any]]  # newest first
    register: list[dict[str, Any]]
    details: dict[str, dict[str, Any]] = field(default_factory=dict)  # fkey -> full finding
    summary: str = ""  # the latest finished run's engine report (Markdown)
    summary_run: str | None = None
    # v0.9.0e: fkey -> evidence rows with ``request`` / ``response`` (reading order).
    evidence: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ").strip() or "-"


def _inline(value: Any) -> str:
    """One line of agent text, without Markdown that could restructure the page."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return re.sub(r"([\\`*_\[\]<>#|])", r"\\\1", text)


def _fence(text: str, lang: str = "") -> str:
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{lang}\n{text.rstrip()}\n{ticks}"


def _demote(markdown: str, levels: int) -> str:
    """Push the headings of embedded Markdown down below the report's own."""
    out = []
    in_code = False
    for line in markdown.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            in_code = not in_code
        if not in_code and re.match(r"^#{1,6}\s", line):
            hashes = len(line) - len(line.lstrip("#"))
            out.append("#" * min(6, hashes + levels) + line[hashes:])
        else:
            out.append(line)
    return "\n".join(out)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "\n".join(f"- {_text(v)}" for v in value if v not in (None, ""))
    if isinstance(value, dict):
        return "\n".join(f"- **{_inline(k)}:** {_text(v)}" for k, v in value.items())
    return str(value)


def counts(register: list[dict[str, Any]]) -> dict[str, int]:
    out = dict.fromkeys(SEVERITIES, 0)
    for f in register:
        if not is_closed(f):
            sev = str(f.get("severity") or "info")
            out[sev if sev in out else "info"] += 1
    return out


def _sev_table(totals: dict[str, int]) -> list[str]:
    return [
        "| Critical | High | Medium | Low | Info |",
        "|---:|---:|---:|---:|---:|",
        "| " + " | ".join(str(totals[s]) for s in SEVERITIES) + " |",
    ]


def _status(f: dict[str, Any]) -> str:
    label = STATUS_LABELS.get(effective_status(f), str(f.get("status") or "open"))
    if f.get("retest_result") == "not_reproduced":
        label += " (not reproduced in the latest run)"
    elif f.get("retest_result") == "reproduced":
        label += " (still reproduced)"
    return label


def _team(runs: list[dict[str, Any]]) -> list[str]:
    if not any(r.get("mode") == "mission" for r in runs):
        return []
    return [
        "Mission runs work as a team: "
        f"**{ROLE_LABELS['main']}** leads and decides, **{ROLE_LABELS['planner']}** plans the "
        f"work, **{ROLE_LABELS['worker']}s** test hands-on, and the **{ROLE_LABELS['verifier']}** "
        f"reproduces each finding independently with a safe proof of concept. The team "
        f"shares facts and leads on the **{GRID}**, and every finished task ends with a "
        f"**{RELAY}** (what was tried, what was found, what comes next).",
        "",
    ]


EVIDENCE_TRIM = 3000
_ROLE_LABELS = {
    "baseline": "Baseline (normal answer)",
    "proof": "Proof",
    "verification": "Sentinel reproduction",
    "supporting": "Supporting",
}


def _trim(text: Any) -> str:
    body = str(text or "").strip()
    return body if len(body) <= EVIDENCE_TRIM else body[:EVIDENCE_TRIM] + "\n…[trimmed]"


def _written_at(full: dict[str, Any]) -> str:
    """When the write-up was last changed, as an ISO-like sortable string."""
    stamp = str(full.get("updated_at") or full.get("timestamp") or "")
    return stamp.replace(" UTC", "").replace(" ", "T")


def evidence_gaps(f: dict[str, Any], full: dict[str, Any], rows: list[dict[str, Any]]) -> list[str]:
    """What the evidence of one finding is missing, in plain words."""
    roles = {str(r.get("role")) for r in rows}
    static = bool(full.get("code_locations")) and not full.get("http_exchange_ids")
    gaps = []
    if not rows:
        gaps.append(
            "No recorded request: the finding rests on source code only."
            if static
            else "No recorded request or response is attached."
        )
    else:
        if not roles & {"proof", "verification"}:
            gaps.append("No request that shows the issue (proof).")
        if "baseline" not in roles:
            gaps.append("No baseline request to compare with.")
    if f.get("verification") != "verified" and not static:
        gaps.append("Not reproduced by a Sentinel.")
    if not str(full.get("counterevidence") or "").strip() and full:
        gaps.append("No counterevidence was considered in the write-up.")
    return gaps


def _evidence_lines(
    f: dict[str, Any], full: dict[str, Any], rows: list[dict[str, Any]], level: int
) -> list[str]:
    h = "#" * level
    lines = [f"{h}# Evidence", ""]
    written = _written_at(full)
    if written and any(str(r.get("created_at") or "") > written for r in rows):
        lines += [
            "> **Note:** evidence was added after this write-up was last changed; "
            "check that the text above still matches it.",
            "",
        ]
    for i, row in enumerate(rows, 1):
        status = f" -> {row['status']}" if row.get("status") is not None else ""
        lines.append(
            f"{i}. **{_ROLE_LABELS.get(str(row.get('role')), 'Supporting')}:** "
            f"{_inline(row.get('method'))} {_inline(row.get('url'))}{status}"
        )
        meta = [
            f"by {_inline(row.get('agent'))}" if row.get("agent") else "",
            f"at {_inline(row.get('created_at'))}",
            f"SHA-256 {str(row.get('sha256') or '')[:16]}",
        ]
        lines.append(f"   - {', '.join(m for m in meta if m)}")
        if row.get("note"):
            lines.append(f"   - {_inline(row.get('note'))}")
        lines.append("")
        if row.get("missing"):
            lines += ["_The snapshot of this request is missing from the evidence store._", ""]
            continue
        if row.get("request"):
            lines += ["Request:", "", _fence(_trim(row["request"]), "http"), ""]
        if row.get("response"):
            lines += ["Response:", "", _fence(_trim(row["response"]), "http"), ""]
    gaps = evidence_gaps(f, full, rows)
    if gaps:
        lines += ["**Evidence gaps:**", ""]
        lines += [f"- {g}" for g in gaps]
        lines.append("")
    return lines


def _finding_detail(
    f: dict[str, Any],
    full: dict[str, Any],
    level: int,
    evidence: list[dict[str, Any]] | None = None,
) -> list[str]:
    h = "#" * level
    sev = str(f.get("severity") or "info")
    lines = [f"{h} {_inline(f.get('title')) or 'Untitled finding'}", ""]
    facts = [
        ("Severity", sev.capitalize()),
        ("CVSS", f.get("cvss")),
        ("Status", _status(f)),
        ("Status note", f.get("status_note")),
        ("Verification", _VERIFY.get(str(f.get("verification") or ""))),
        (
            "Endpoint",
            " ".join(x for x in (f.get("method"), f.get("endpoint")) if x) or None,
        ),
        ("CWE", full.get("cwe")),
        ("Proof basis", _BASIS.get(str(f.get("proof_basis") or ""))),
        ("Confidence", full.get("confidence")),
        ("CVE", full.get("cve")),
        ("First seen", f.get("first_seen")),
        ("Last seen", f.get("last_seen")),
        ("Finding key", f.get("fkey")),
    ]
    for label, value in facts:
        if value not in (None, ""):
            lines.append(f"- **{label}:** {_inline(value)}")
    lines.append("")
    for key, label in _SECTIONS:
        body = _text(full.get(key))
        if not body:
            continue
        lines += [f"{h}# {label}", ""]
        lines += [_fence(body, "text") if key == "poc_script_code" else body, ""]
    if not full:
        lines += ["_The full write-up of this finding is no longer on disk._", ""]
    lines += _evidence_lines(f, full, evidence or [], level)
    return lines


def _run_mode(run: dict[str, Any]) -> str:
    mode = str(_MODES.get(run.get("mode") or "strix", run.get("mode")))
    return f"{mode} (changed files only)" if run.get("source_scope") == "changed" else mode


def _summary_note(rep: TargetReport) -> list[str]:
    """Says so when the summary comes from a run that did not review all of the source."""
    run = next((r for r in rep.runs if r["id"] == rep.summary_run), {})
    if run.get("source_scope") != "changed":
        return []
    return ["This run reviewed only the source files that changed since an earlier run.", ""]


def target_sections(rep: TargetReport, level: int = 2) -> list[str]:
    """The body of one target's report; ``level`` is its top heading level."""
    t, h = rep.target, "#" * level
    open_findings = [f for f in rep.register if not is_closed(f)]
    closed = [f for f in rep.register if is_closed(f)]
    finished = [r for r in rep.runs if r.get("ended_at")]
    window = (
        f"{min(str(r.get('started_at') or r['created_at']) for r in rep.runs)[:10]}"
        f" to {max(str(r.get('ended_at') or r['created_at']) for r in rep.runs)[:10]}"
        if rep.runs
        else "no runs yet"
    )
    lines = [f"{h} Scope", ""]
    lines += [f"- **In scope:** {_inline(s)}" for s in t.get("scope") or []] or [
        f"- **Source code only:** {_inline(t.get('source_dir'))}"
    ]
    lines += [f"- **Excluded:** {_inline(s)}" for s in t.get("exclude") or []]
    lines += [
        f"- **Scope guard:** {_inline(t.get('guard_template'))}",
        f"- **Testing period:** {window} ({len(rep.runs)} runs, {len(finished)} finished)",
    ]
    if t.get("whitebox") and t.get("scope"):
        lines.append(f"- **Source code reviewed:** {_inline(t.get('source_dir'))}")
    if t.get("goal"):
        lines.append(f"- **Goal:** {_inline(t.get('goal'))}")
    lines.append("")

    lines += [f"{h} Summary", ""]
    lines += _sev_table(counts(rep.register))
    lines += [
        "",
        f"{len(open_findings)} open findings, {len(closed)} closed "
        "(fixed, accepted risk or false positive).",
        "",
    ]
    lines += _team(rep.runs)

    if rep.register:
        lines += [f"{h} Findings", ""]
        lines += [
            "| # | Severity | Title | Status | Endpoint | CVSS |",
            "|---:|---|---|---|---|---:|",
        ]
        for i, f in enumerate(rep.register, 1):
            endpoint = " ".join(x for x in (f.get("method"), f.get("endpoint")) if x)
            lines.append(
                f"| {i} | {_cell(str(f.get('severity') or 'info').capitalize())} "
                f"| {_cell(f.get('title'))} | {_cell(_status(f))} | {_cell(endpoint)} "
                f"| {_cell(f.get('cvss'))} |"
            )
        lines.append("")

    if open_findings:
        lines += [f"{h} Finding details", ""]
        for f in open_findings:
            key = str(f.get("fkey"))
            lines += _finding_detail(
                f, rep.details.get(key, {}), level + 1, rep.evidence.get(key, [])
            )

    if closed:
        lines += [f"{h} Closed findings", ""]
        for f in closed:
            note = f" ({_inline(f['status_note'])})" if f.get("status_note") else ""
            lines.append(
                f"- **{_inline(f.get('title'))}** [{f.get('severity') or 'info'!s}]: "
                f"{_status(f)}{note}"
            )
        lines.append("")

    if rep.summary.strip():
        lines += [f"{h} Engine summary (run {_inline(rep.summary_run or '')})", ""]
        lines += _summary_note(rep)
        lines += [_demote(rep.summary.strip(), level), ""]

    if rep.runs:
        lines += [f"{h} Run history", ""]
        lines += ["| Run | Mode | Status | Started | Ended | Findings | Model |"]
        lines += ["|---|---|---|---|---|---:|---|"]
        for r in rep.runs:
            lines.append(
                f"| {_cell(r['id'])} | {_cell(_run_mode(r))} "
                f"| {_cell(r.get('status'))} | {_cell(r.get('started_at'))} "
                f"| {_cell(r.get('ended_at'))} | {len(r.get('findings') or [])} "
                f"| {_cell(r.get('model'))} |"
            )
        lines.append("")
    return lines


_FOOTER = (
    "---\n\n"
    "## Disclaimer\n\n"
    "This report records an assessment of the systems listed above, carried out with Senko, "
    "an AI-assisted penetration testing tool, under the system owner's authorization. "
    "It reflects only what was tested, in the stated scope, at the time of testing. Findings "
    "come from autonomous AI agents: they may be incomplete or include false positives, and "
    "should be reviewed by a qualified person before they are acted on. The absence of a "
    "finding does not mean the system is secure.\n\n"
    'The report is provided "as is", without warranty of any kind. The authors and '
    "contributors of Senko and Strix are not responsible for how this report or the tool is "
    "used, or for any damage arising from either.\n\n"
    "_Generated by Senko (Modified by Kaolat), based on Strix (Apache-2.0)._\n"
)


def target_markdown(rep: TargetReport) -> str:
    t = rep.target
    lines = [
        f"# Penetration test report: {_inline(t.get('name'))}",
        "",
        f"**Client:** {_inline(rep.tenant.get('name'))}  ",
        f"**Generated:** {_now()}",
        "",
        *target_sections(rep, 2),
        _FOOTER,
    ]
    return "\n".join(lines)


def tenant_markdown(tenant: dict[str, Any], reps: list[TargetReport]) -> str:
    totals = dict.fromkeys(SEVERITIES, 0)
    for rep in reps:
        for sev, n in counts(rep.register).items():
            totals[sev] += n
    lines = [
        f"# Penetration test report: {_inline(tenant.get('name'))}",
        "",
        f"**Generated:** {_now()}  ",
        f"**Targets:** {len(reps)}",
        "",
    ]
    if tenant.get("contact"):
        lines += [f"**Contact:** {_inline(tenant['contact'])}", ""]
    lines += ["## Summary", "", "Open findings over all targets:", "", *_sev_table(totals), ""]
    if reps:
        lines += ["| Target | Critical | High | Medium | Low | Info | Last run |"]
        lines += ["|---|---:|---:|---:|---:|---:|---|"]
        for rep in reps:
            c = counts(rep.register)
            last = rep.runs[0] if rep.runs else None
            last_text = (
                f"{last['status']} {str(last.get('ended_at') or last['created_at'])[:10]}"
                if last
                else "-"
            )
            lines.append(
                f"| {_cell(rep.target.get('name'))} | "
                + " | ".join(str(c[s]) for s in SEVERITIES)
                + f" | {_cell(last_text)} |"
            )
        lines.append("")
    for rep in reps:
        lines += [f"## Target: {_inline(rep.target.get('name'))}", ""]
        lines += target_sections(rep, 3)
    lines.append(_FOOTER)
    return "\n".join(lines)


_CSS = """
:root{--bolt:#1fb6ff;--bolt2:#7df9ff;--ink:#05070a;--panel:#0b1118;--line:#1c2a38;
 --text:#dbe7f3;--muted:#8aa0b5}
*{box-sizing:border-box}
body{margin:0;background:var(--ink);color:var(--text);font:15px/1.6 system-ui,
 -apple-system,"Segoe UI",Roboto,"Noto Sans Thai",sans-serif}
.wrap{max-width:980px;margin:0 auto;padding:40px 28px 60px}
.brand{display:flex;align-items:center;gap:10px;color:var(--bolt2);font-weight:600;
 letter-spacing:.08em;text-transform:uppercase;font-size:12px;
 border-bottom:1px solid var(--line);padding-bottom:14px;margin-bottom:28px}
.brand svg{filter:drop-shadow(0 0 6px rgba(31,182,255,.8))}
h1{font-size:30px;color:#fff;margin:0 0 12px}
h2{font-size:21px;color:var(--bolt2);border-bottom:1px solid var(--line);
 padding-bottom:6px;margin-top:40px}
h3{font-size:18px;color:#fff;margin-top:30px}
h4,h5,h6{font-size:15px;color:var(--bolt);text-transform:uppercase;letter-spacing:.05em;
 margin:20px 0 6px}
a{color:var(--bolt)}
table{border-collapse:collapse;width:100%;margin:12px 0;font-size:13.5px}
th,td{border:1px solid var(--line);padding:7px 10px;text-align:left;vertical-align:top}
th{background:var(--panel);color:var(--muted);font-weight:600}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
 font-size:12.5px}
pre{background:var(--panel);border:1px solid var(--line);border-radius:8px;padding:12px;
 overflow:auto;white-space:pre-wrap;word-break:break-word}
:not(pre)>code{background:var(--panel);padding:1px 5px;border-radius:4px}
hr{border:0;border-top:1px solid var(--line);margin:40px 0 16px}
em{color:var(--muted)}
.sev{display:inline-block;border-radius:999px;padding:0 9px;font-size:12px;
 font-weight:600;color:#05070a}
@media print{
 :root{--ink:#fff;--panel:#f3f6f9;--line:#cfd8e3;--text:#111;--muted:#4b5563;
 --bolt2:#0b6fa4;--bolt:#0b6fa4}
 h1{color:#000}h3{color:#000}.wrap{padding:0}
 h2,h3{break-after:avoid}pre,table{break-inside:avoid}
}
"""
_BOLT = (
    '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#1fb6ff" '
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
    '<path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/></svg>'
)


def _badges(body: str) -> str:
    """Colour the severity words in table cells (the HTML is already escaped)."""
    for sev, color in _SEV_COLORS.items():
        body = body.replace(
            f"<td>{sev.capitalize()}</td>",
            f'<td><span class="sev" style="background:{color}">{sev.capitalize()}</span></td>',
        )
    return body


def to_html(markdown: str, title: str) -> str:
    md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")
    body = _badges(md.render(markdown))
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{html.escape(title)}</title><style>{_CSS}</style></head>"
        f'<body><div class="wrap"><div class="brand">{_BOLT} Senko · Penetration test report</div>'
        f"{body}</div></body></html>\n"
    )


def file_name(name: str, fmt: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-.")[:60] or "report"
    return f"senko-report-{slug}-{datetime.now(UTC).strftime('%Y%m%d')}.{fmt}"


__all__ = [
    "FORMATS",
    "TargetReport",
    "file_name",
    "target_markdown",
    "tenant_markdown",
    "to_html",
]
