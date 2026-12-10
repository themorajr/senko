"""Skills page: the engine's built-in skills plus custom skills added from the web.

Built-in skills ship with the engine under ``strix/skills/<category>/<name>.md``.
Custom skills live under ``<data>/skills/<category>/<name>.md`` and reach every run
through ``STRIX_SKILLS_DIR``; switched-off skills reach it through
``STRIX_DISABLED_SKILLS``. Both are global: they apply to every run of every tenant.

Skills that every agent loads by default (``CORE_SKILLS`` and the internal
categories ``scan_modes``, ``coordination``, ``analysis``) are shown but locked.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Any

import yaml

from strix.skills import (
    CORE_SKILLS,
    DISABLED_SKILLS_ENV,
    SKILLS_DIR_ENV,
)
from strix.utils.resource_paths import get_strix_resource_path


SETTINGS_KEY = "skills"
INTERNAL_CATEGORIES = frozenset({"scan_modes", "coordination", "analysis"})
NAME_PATTERN = r"^[a-z0-9][a-z0-9_]{1,63}$"
MAX_SKILL_BYTES = 200_000
_NAME_RE = re.compile(NAME_PATTERN)
_FRONTMATTER = re.compile(r"^---\s*\n(?P<body>.*?)\n---\s*\n", re.DOTALL)


class SkillError(ValueError):
    """A custom skill that cannot be saved; ``field`` names the bad input."""

    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


def builtin_dir() -> Path:
    return get_strix_resource_path("skills")


def custom_dir(data_dir: Path) -> Path:
    return data_dir / "skills"


def split_frontmatter(text: str) -> tuple[dict[str, str], str]:
    """Frontmatter as a str->str mapping (empty if missing or invalid) plus the body."""
    match = _FRONTMATTER.match(text)
    if match is None:
        return {}, text.lstrip()
    try:
        parsed = yaml.safe_load(match.group("body"))
    except yaml.YAMLError:
        parsed = None
    body = text[match.end() :].lstrip()
    if not isinstance(parsed, dict):
        return {}, body
    return {str(k): "" if v is None else str(v) for k, v in parsed.items()}, body


def _iter_files(root: Path) -> list[tuple[str, str, Path]]:
    if not root.is_dir():
        return []
    found: list[tuple[str, str, Path]] = []
    for category in sorted(root.iterdir()):
        if not category.is_dir() or category.name.startswith(("__", ".")):
            continue
        found.extend(
            (category.name, path.stem, path)
            for path in sorted(category.glob("*.md"))
            if not path.name.startswith("__")
        )
    return found


def _entry(category: str, name: str, path: Path, source: str, disabled: set[str]) -> dict[str, Any]:
    key = f"{category}/{name}"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError):
        text = ""
    meta, _ = split_frontmatter(text)
    locked = key in CORE_SKILLS or category in INTERNAL_CATEGORIES
    return {
        "key": key,
        "category": category,
        "name": name,
        "title": meta.get("name") or name,
        "description": " ".join(meta.get("description", "").split()),
        "source": source,
        "locked": locked,
        "internal": category in INTERNAL_CATEGORIES,
        "enabled": locked or key not in disabled,
        "size": len(text.encode("utf-8")),
    }


def list_skills(data_dir: Path, disabled: list[str]) -> list[dict[str, Any]]:
    """Every skill, custom first. A custom skill with a built-in's key replaces it."""
    off = set(disabled)
    custom = [_entry(c, n, p, "custom", off) for c, n, p in _iter_files(custom_dir(data_dir))]
    taken = {item["key"] for item in custom}
    builtin = [
        _entry(c, n, p, "builtin", off)
        for c, n, p in _iter_files(builtin_dir())
        if f"{c}/{n}" not in taken
    ]
    return custom + builtin


def find_skill(data_dir: Path, key: str) -> tuple[Path, str] | None:
    """The file behind ``category/name`` and whether it is custom or built-in."""
    category, _, name = key.partition("/")
    if not _NAME_RE.match(category) or not _NAME_RE.match(name):
        return None
    for root, source in ((custom_dir(data_dir), "custom"), (builtin_dir(), "builtin")):
        path = root / category / f"{name}.md"
        if path.is_file():
            return path, source
    return None


def read_skill(data_dir: Path, key: str, disabled: list[str]) -> dict[str, Any] | None:
    found = find_skill(data_dir, key)
    if found is None:
        return None
    path, source = found
    category, _, name = key.partition("/")
    entry = _entry(category, name, path, source, set(disabled))
    entry["content"] = path.read_text(encoding="utf-8")
    return entry


def _check_names(data_dir: Path, category: str, name: str) -> None:
    if not _NAME_RE.match(category):
        raise SkillError("category", "use 2-64 lowercase letters, digits or _")
    if category in INTERNAL_CATEGORIES:
        raise SkillError("category", f"'{category}' is reserved for the engine")
    if not _NAME_RE.match(name):
        raise SkillError("name", "use 2-64 lowercase letters, digits or _")
    # Replacing a built-in skill is not offered: it would silently change the
    # engine's own playbooks for every run.
    for c, n, _ in _iter_files(builtin_dir()):
        if n == name:
            raise SkillError("name", f"'{name}' is a built-in skill ({c}/{n}); pick another name")
    # A bare name used in two categories is ambiguous for agents (load_skill refuses it).
    for c, n, _ in _iter_files(custom_dir(data_dir)):
        if n == name and c != category:
            raise SkillError("name", f"'{name}' already exists as {c}/{n}; pick another name")


def validate_custom(
    data_dir: Path, category: str, name: str, description: str, content: str
) -> str:
    """Check a custom skill and return the file text to write (with frontmatter)."""
    _check_names(data_dir, category, name)
    if len(content.encode("utf-8")) > MAX_SKILL_BYTES:
        raise SkillError("content", f"a skill can be at most {MAX_SKILL_BYTES // 1000} KB")
    if "\x00" in content:
        raise SkillError("content", "the file is not text")
    meta, body = split_frontmatter(content)
    if not body.strip():
        raise SkillError("content", "the skill has no content")
    if meta.get("template"):
        # Templated skills are rendered with StrictUndefined; a mistake there would
        # blank the system prompt of every agent, so custom skills stay plain text.
        raise SkillError("content", "custom skills cannot use 'template:' frontmatter")
    description = " ".join((description or meta.get("description", "")).split())
    if not description:
        raise SkillError("description", "describe when agents should use this skill")
    if len(description) > 500:
        raise SkillError("description", "keep the description under 500 characters")
    title = meta.get("name") or name
    head = yaml.safe_dump(
        {"name": title, "description": description}, allow_unicode=True, sort_keys=False
    )
    return f"---\n{head}---\n\n{body.rstrip()}\n"


def save_custom(data_dir: Path, category: str, name: str, text: str) -> Path:
    folder = custom_dir(data_dir) / category
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{name}.md"
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-", suffix=".md")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(text)
    Path(tmp).replace(target)
    return target


def delete_custom(data_dir: Path, key: str) -> bool:
    found = find_skill(data_dir, key)
    if found is None or found[1] != "custom":
        return False
    path = found[0]
    path.unlink()
    if not any(path.parent.iterdir()):
        path.parent.rmdir()
    return True


def engine_env(data_dir: Path, disabled: list[str]) -> dict[str, str]:
    """Environment that gives a run the custom skills and the switched-off list."""
    env: dict[str, str] = {}
    root = custom_dir(data_dir)
    if root.is_dir() and any(root.iterdir()):
        env[SKILLS_DIR_ENV] = str(root)
    if disabled:
        env[DISABLED_SKILLS_ENV] = ",".join(sorted(set(disabled)))
    return env
