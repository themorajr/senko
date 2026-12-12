"""Scanner output -> Grid facts and leads, without the LLM (v0.9.0g).

A Striker that ran nmap, nuclei, httpx or ffuf calls ``import_scan`` with the output
file's path in the sandbox; the engine reads the file, parses it here and writes the
facts (hosts, open services, technologies, endpoints) and nuclei matches (leads) to
the Grid. Nothing of the file passes through the model, so a big scan costs no tokens.
The operator can import the same files from the Grid tab.

Formats: nmap XML (``-oX``), nuclei JSON lines (``-jsonl``), httpx JSON lines
(``-json``), ffuf JSON (``-of json``). ``kind="auto"`` sniffs the format.
"""

from __future__ import annotations

import json
import logging
import shlex
from typing import TYPE_CHECKING, Any, Literal
from xml.etree.ElementTree import ParseError  # nosec B405 - only the error type

from agents import RunContextWrapper, function_tool
from defusedxml import ElementTree  # type: ignore[import-untyped]


if TYPE_CHECKING:
    from agents import Tool


logger = logging.getLogger(__name__)

ScanKind = Literal["auto", "nmap", "nuclei", "httpx", "ffuf"]
MAX_BYTES = 8 * 1024 * 1024
MAX_FACTS = 400
MAX_LEADS = 100
_SEVERITY = {"critical", "high", "medium", "low", "info"}


def sniff(text: str) -> str:
    head = text.lstrip()[:2000]
    if head.startswith("<?xml") or "<nmaprun" in head:
        return "nmap"
    if head.startswith("{") and '"results"' in head and '"commandline"' in head:
        return "ffuf"
    first = head.splitlines()[0] if head else ""
    if '"template-id"' in first or ('"template"' in first and '"matched-at"' in first):
        return "nuclei"
    if '"status_code"' in first or '"status-code"' in first or '"webserver"' in first:
        return "httpx"
    return "unknown"


def _fact(kind: str, value: str, detail: str = "") -> dict[str, Any]:
    return {"kind": kind, "value": value[:1000], "detail": (detail or None) and detail[:2000]}


def parse_nmap(text: str) -> dict[str, list[dict[str, Any]]]:
    root = ElementTree.fromstring(text.encode("utf-8"))
    facts: list[dict[str, Any]] = []
    for host in root.iter("host"):
        status = host.find("status")
        if status is not None and status.get("state") not in (None, "up"):
            continue
        addr = next((a.get("addr") for a in host.iter("address") if a.get("addrtype") != "mac"), "")
        names = [n.get("name") for n in host.iter("hostname") if n.get("name")]
        label = names[0] if names else addr
        if not label:
            continue
        facts.append(_fact("host", label, f"address {addr}" if names and addr else ""))
        for port in host.iter("port"):
            state = port.find("state")
            if state is None or state.get("state") != "open":
                continue
            service = port.find("service")
            name = service.get("name", "") if service is not None else ""
            product = " ".join(
                x
                for x in (
                    service.get("product", "") if service is not None else "",
                    service.get("version", "") if service is not None else "",
                )
                if x
            )
            value = f"{label}:{port.get('portid')}/{port.get('protocol', 'tcp')} {name}".strip()
            facts.append(_fact("service", value, product))
            if product:
                facts.append(_fact("tech", product, f"on {label}:{port.get('portid')}"))
    return {"facts": facts, "leads": []}


def _json_lines(text: str) -> list[dict[str, Any]]:
    rows = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith("{"):
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def parse_nuclei(text: str) -> dict[str, list[dict[str, Any]]]:
    leads: list[dict[str, Any]] = []
    facts: list[dict[str, Any]] = []
    for row in _json_lines(text):
        info = _dict(row.get("info"))
        name = str(info.get("name") or row.get("template-id") or "nuclei match")
        severity = str(info.get("severity") or "info").lower()
        where = str(row.get("matched-at") or row.get("host") or "")
        if severity == "info":
            kind = "tech" if "tech" in str(info.get("tags")) else "note"
            facts.append(_fact(kind, f"{name} at {where}"))
            continue
        cwe = _dict(info.get("classification")).get("cwe-id")
        leads.append(
            {
                "title": f"{name} (nuclei {row.get('template-id', '')})".strip(),
                "endpoint": where[:1000],
                "severity": severity if severity in _SEVERITY else "info",
                "vuln_class": (str(cwe[0]) if isinstance(cwe, list) and cwe else None),
                "summary": (
                    f"Unverified nuclei match ({row.get('template-id')}). "
                    f"Matcher: {row.get('matcher-name', '-')}. Reproduce before filing."
                )[:8000],
            }
        )
    return {"facts": facts, "leads": leads}


def parse_httpx(text: str) -> dict[str, list[dict[str, Any]]]:
    facts: list[dict[str, Any]] = []
    for row in _json_lines(text):
        url = str(row.get("url") or row.get("input") or "")
        if not url:
            continue
        status = row.get("status_code") or row.get("status-code")
        title = str(row.get("title") or "")
        facts.append(_fact("endpoint", f"GET {url}", f"status {status}; title {title}".strip()))
        tech = row.get("tech") or row.get("technologies") or []
        server = row.get("webserver")
        items = [*(tech if isinstance(tech, list) else []), *([server] if server else [])]
        facts.extend(_fact("tech", str(item), f"on {url}") for item in items)
    return {"facts": facts, "leads": []}


def parse_ffuf(text: str) -> dict[str, list[dict[str, Any]]]:
    data = json.loads(text)
    facts = []
    for row in data.get("results") or [] if isinstance(data, dict) else []:
        if not isinstance(row, dict) or not row.get("url"):
            continue
        detail = f"status {row.get('status')}, {row.get('length')} bytes (ffuf)"
        facts.append(_fact("endpoint", f"GET {row['url']}", detail))
    return {"facts": facts, "leads": []}


PARSERS = {"nmap": parse_nmap, "nuclei": parse_nuclei, "httpx": parse_httpx, "ffuf": parse_ffuf}


def parse_scan(text: str, kind: str = "auto") -> dict[str, Any]:
    """``{"kind", "facts", "leads"}`` or ``{"error"}``; capped at MAX_FACTS / MAX_LEADS."""
    kind = sniff(text) if kind == "auto" else kind
    parser = PARSERS.get(kind)
    if parser is None:
        return {
            "error": "unknown format: give kind nmap (XML), nuclei, httpx (JSON lines) "
            "or ffuf (JSON)"
        }
    try:
        parsed = parser(text)
    except (ParseError, ValueError, TypeError, AttributeError) as exc:
        return {"error": f"could not parse the {kind} output: {exc}"}
    seen: set[tuple[str, str]] = set()
    facts = []
    for fact in parsed["facts"]:
        key = (fact["kind"], fact["value"])
        if key not in seen:
            seen.add(key)
            facts.append(fact)
    return {"kind": kind, "facts": facts[:MAX_FACTS], "leads": parsed["leads"][:MAX_LEADS]}


@function_tool(timeout=180)
async def import_scan(ctx: RunContextWrapper, path: str, kind: ScanKind = "auto") -> str:
    """Put a scanner's output file on the Grid as facts and leads, without reading it yourself.

    Run nmap with -oX, nuclei with -jsonl, httpx with -json or ffuf with -of json into a
    file, then call this with the file's path. Hosts, services, technologies and
    endpoints become Grid facts; nuclei matches become unverified leads. Saves tokens:
    the file never enters your conversation.

    Args:
        path: The output file in your sandbox (e.g. /workspace/scans/nmap.xml).
        kind: auto (sniff), nmap, nuclei, httpx or ffuf.
    """
    from strix.tools.blackboard.client import dumps, post, worker_env  # noqa: PLC0415

    if worker_env() is None:
        return dumps({"success": False, "error": "no Grid in this run"})
    inner = ctx.context if isinstance(ctx.context, dict) else {}
    session = inner.get("sandbox_session")
    if session is None:
        return dumps({"success": False, "error": "no sandbox in this context"})
    try:
        result = await session.exec(
            "sh", "-c", f"head -c {MAX_BYTES} {shlex.quote(path)}", shell=False, timeout=60
        )
    except Exception as exc:  # noqa: BLE001 - reported to the agent
        return dumps({"success": False, "error": f"cannot read {path}: {exc}"})
    if int(result.exit_code) != 0:
        return dumps({"success": False, "error": result.stderr.decode(errors="replace")[:500]})
    parsed = parse_scan(result.stdout.decode("utf-8", errors="replace"), kind)
    if "error" in parsed:
        return dumps({"success": False, **parsed})
    facts, leads = parsed["facts"], parsed["leads"]
    for start in range(0, len(facts), 40):
        await post("facts", {"facts": facts[start : start + 40]})
    for lead in leads:
        await post("findings", lead)
    return dumps(
        {
            "success": True,
            "kind": parsed["kind"],
            "facts": len(facts),
            "leads": len(leads),
            "note": "search_blackboard to read them; reproduce nuclei leads before filing",
        }
    )


def scan_tools() -> tuple[Tool, ...]:
    return (import_scan,)


__all__ = ["PARSERS", "import_scan", "parse_scan", "scan_tools", "sniff"]
