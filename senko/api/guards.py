"""Saved guard templates: reusable scope-guard presets for new and edited targets.

A template stores only what the scope guard already enforces: one of the guard modes
(strict / domain / network / off, ``strix/core/scope_guard.py``), an Exclude list and
rules-of-engagement notes. Picking one in the target form copies those values into
the target (mode set, excludes and notes added), so later edits of the template do
not change existing targets. Stored in setting ``guard_templates`` as a list.
"""

from __future__ import annotations

from typing import Any

from senko.api.instruction import classify_target
from strix.core.scope_guard import TEMPLATES


SETTING_KEY = "guard_templates"
MAX_TEMPLATES = 100
MAX_EXCLUDES = 500


class GuardTemplateError(ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


def load(stored: Any) -> list[dict[str, Any]]:
    return [t for t in (stored or []) if isinstance(t, dict) and t.get("id")]


def clean(data: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalise one template (without id)."""
    name = str(data.get("name") or "").strip()
    if not name:
        raise GuardTemplateError("name", "Give the template a name.")
    mode = str(data.get("mode") or "").strip()
    if mode not in TEMPLATES:
        raise GuardTemplateError("mode", f"Choose one of: {', '.join(TEMPLATES)}")
    exclude = list(
        dict.fromkeys(str(item).strip() for item in data.get("exclude") or [] if str(item).strip())
    )
    if len(exclude) > MAX_EXCLUDES:
        raise GuardTemplateError("exclude", f"At most {MAX_EXCLUDES} exclusions.")
    bad = [item for item in exclude if classify_target(item) is None]
    if bad:
        raise GuardTemplateError("exclude", f"Not a URL, domain, IP or CIDR: {bad[0]}")
    return {
        "name": name[:80],
        "description": str(data.get("description") or "").strip()[:300],
        "mode": mode,
        "exclude": exclude,
        "notes": str(data.get("notes") or "").strip()[:4000],
        # v0.9.0f: optional noise profile copied into the target ("" = leave as is).
        "noise": str(data.get("noise") or "")
        if str(data.get("noise") or "") in ("quiet", "balanced", "aggressive")
        else "",
    }


def upsert(
    current: list[dict[str, Any]], template_id: str, data: dict[str, Any], stamp: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The list with one template added or replaced; names stay unique."""
    item = clean(data)
    if any(
        t["id"] != template_id and str(t.get("name", "")).lower() == item["name"].lower()
        for t in current
    ):
        raise GuardTemplateError("name", "A template with this name already exists.")
    existing = next((t for t in current if t["id"] == template_id), None)
    if existing is None and len(current) >= MAX_TEMPLATES:
        raise GuardTemplateError("name", f"At most {MAX_TEMPLATES} templates.")
    saved = {
        "id": template_id,
        **item,
        "created_at": existing.get("created_at", stamp) if existing else stamp,
        "updated_at": stamp,
    }
    rest = [t for t in current if t["id"] != template_id]
    items = sorted([*rest, saved], key=lambda t: str(t["name"]).lower())
    return items, saved
