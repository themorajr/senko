"""Parse and validate a free-text target instruction.

Users can type one block of text with section headings instead of filling every
field. Recognized headings (case-insensitive, optional ``#`` or trailing ``:``):

    Scope / Targets / In scope
    Exclude / Out of scope
    Guard / Guard template
    Run / Level / Run level
    Goal
    Model
    Notes / Instructions

List sections take one item per line (``-`` / ``*`` bullets allowed) or comma
separated values. Anything before the first heading counts as notes.
"""

from __future__ import annotations

import ipaddress
import re
from typing import Any

from senko.api.levels import RUN_LEVELS
from strix.core.safe_url import split_url
from strix.core.scope_guard import TEMPLATES


_HEADINGS = {
    "scope": "scope",
    "targets": "scope",
    "target": "scope",
    "in scope": "scope",
    "exclude": "exclude",
    "excludes": "exclude",
    "out of scope": "exclude",
    "guard": "guard_template",
    "guard template": "guard_template",
    "run": "run_level",
    "level": "run_level",
    "run level": "run_level",
    "goal": "goal",
    "model": "model",
    "budget": "budget_usd",
    "notes": "notes",
    "instructions": "notes",
    "instruction": "notes",
}
_HEADING_RE = re.compile(r"^\s*#*\s*([A-Za-z ]+?)\s*:\s*(.*)$")
_LEVEL_ALIASES = {"medium": "med", "x-high": "xhigh", "x high": "xhigh"}
_MONEY_RE = re.compile(r"(\d+(?:\.\d+)?)")
_HOST_RE = re.compile(r"^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$", re.I)


def parse_instruction(text: str) -> dict[str, Any]:
    sections: dict[str, list[str]] = {"notes": []}
    current = "notes"
    for raw in text.splitlines():
        match = _HEADING_RE.match(raw)
        if match and match.group(1).strip().lower() in _HEADINGS:
            current = _HEADINGS[match.group(1).strip().lower()]
            sections.setdefault(current, [])
            rest = match.group(2).strip()
            if rest:
                sections[current].append(rest)
            continue
        sections.setdefault(current, []).append(raw)

    def items(key: str) -> list[str]:
        out: list[str] = []
        for line in sections.get(key, []):
            for part in line.split(","):
                item = part.strip().lstrip("-*•").strip()
                if item and item not in out:
                    out.append(item)
        return out

    def single(key: str) -> str | None:
        joined = " ".join(line.strip() for line in sections.get(key, []) if line.strip())
        return joined or None

    raw_level = (single("run_level") or "").lower()
    level = _LEVEL_ALIASES.get(raw_level, raw_level) or None
    guard = (single("guard_template") or "").lower() or None
    money = _MONEY_RE.search((single("budget_usd") or "").replace(",", ""))
    return {
        "scope": items("scope"),
        "exclude": items("exclude"),
        "guard_template": guard,
        "run_level": level,
        "goal": single("goal"),
        "model": single("model"),
        "budget_usd": float(money.group(1)) if money else 0.0,
        "notes": "\n".join(sections.get("notes", [])).strip() or None,
    }


def classify_target(value: str) -> str | None:
    """Return the target kind, or None when it is not a valid target."""
    text = value.strip()
    if "://" in text:
        parts = split_url(text)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None
        try:
            parts.port  # noqa: B018 - raises when the port is not a number from 0 to 65535
        except ValueError:
            return None
        return "url"
    try:
        net = ipaddress.ip_network(text, strict=False)
    except ValueError:
        pass
    else:
        return "ip" if net.num_addresses == 1 else "cidr"
    return "domain" if _HOST_RE.match(text) else None


def validate_target(data: dict[str, Any]) -> list[dict[str, str]]:
    """Field-level problems with a target definition. Empty means valid."""
    problems: list[dict[str, str]] = []
    scope = data.get("scope") or []
    if not scope and not data.get("whitebox"):  # whitebox without a URL = code-only scan
        problems.append({"field": "scope", "message": "Add at least one in-scope target."})
    problems.extend(
        {"field": field, "message": f"Not a URL, domain, IP or CIDR: {item}"}
        for field, items in (("scope", scope), ("exclude", data.get("exclude") or []))
        for item in items
        if classify_target(item) is None
    )
    template = data.get("guard_template")
    if template not in TEMPLATES:
        problems.append(
            {"field": "guard_template", "message": f"Choose one of: {', '.join(TEMPLATES)}"}
        )
    level = data.get("run_level")
    if level not in RUN_LEVELS:
        problems.append(
            {"field": "run_level", "message": f"Choose one of: {', '.join(RUN_LEVELS)}"}
        )
    elif RUN_LEVELS[level]["needs_goal"] and not (data.get("goal") or "").strip():
        problems.append({"field": "goal", "message": "X-High needs a goal to work towards."})
    if not (data.get("model") or "").strip():
        problems.append({"field": "model", "message": "Choose a model."})
    overlap = set(scope) & set(data.get("exclude") or [])
    if overlap:
        problems.append(
            {
                "field": "exclude",
                "message": f"In both Scope and Exclude: {', '.join(sorted(overlap))}",
            }
        )
    return problems
