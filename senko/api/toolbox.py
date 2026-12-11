"""Tool library: scripts that mission agents saved so others can run them again.

A Striker that writes a working script (a fuzzer for one parameter, a login helper,
a token decoder) saves it with ``save_tool``; every later agent, in this mission or a
later one, on any target, can find it with ``list_tools`` and run it with
``run_tool``. The engine runs a tool only inside the run's sandbox; this module just
stores it.

One library for all targets (Park, Dec 11): a tool keeps the target it was made on
(``origin_target_id``) for the UI and for ranking, but it is never limited to it.
Names are unique across the library; saving an existing name makes a new version and
keeps the old source in ``agent_tool_versions``.
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any

from senko.api.db import new_id, now


if TYPE_CHECKING:
    from senko.api.db import Store


LANGUAGES = ("python", "bash")
EXTENSIONS = {"python": "py", "bash": "sh"}
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,47}$")
MAX_SOURCE = 64 * 1024
MAX_DESCRIPTION = 1000
MAX_USAGE = 2000
MAX_TAGS = 10
MAX_TOOLS = 200
LIST_LIMIT = 15

_SUMMARY_COLUMNS = (
    "id, name, description, language, usage, tags, version, based_on, enabled, origin_target_id,"
    " origin_run_id, created_by, target_id, run_id, updated_by, uses, ok_count, fail_count,"
    " last_used_at, last_used_by, created_at, updated_at"
)


class ToolError(ValueError):
    """A save the library refuses; the message is shown to the agent or operator."""


def norm_name(value: Any) -> str:
    return re.sub(r"[^a-z0-9_-]+", "_", str(value or "").strip().lower()).strip("_-")[:48]


def _tags(value: Any) -> list[str]:
    items = value if isinstance(value, list) else str(value or "").split(",")
    out: list[str] = []
    for item in items:
        tag = norm_name(item)[:24]
        if tag and tag not in out:
            out.append(tag)
    return out[:MAX_TAGS]


def _row(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    data = dict(row)
    try:
        data["tags"] = json.loads(data.get("tags") or "[]")
    except ValueError:
        data["tags"] = []
    data["enabled"] = bool(data.get("enabled"))
    return data


class ToolLibrary:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.db = store.db

    # -- reads ----------------------------------------------------------------

    def get(self, tool_id: str) -> dict[str, Any] | None:
        return _row(self.db.one("SELECT * FROM agent_tools WHERE id = ?", (tool_id,)))

    def by_name(self, name: str) -> dict[str, Any] | None:
        return _row(self.db.one("SELECT * FROM agent_tools WHERE name = ?", (norm_name(name),)))

    def count(self) -> int:
        row = self.db.one("SELECT count(*) AS n FROM agent_tools")
        return int(row["n"]) if row else 0

    def search(
        self,
        *,
        query: str = "",
        target_id: str | None = None,
        enabled_only: bool = False,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Tools matching ``query`` (name, description, usage, tags); the target's own first."""
        where: list[str] = []
        args: list[Any] = []
        if enabled_only:
            where.append("enabled = 1")
        for word in query.lower().split()[:6]:
            like = f"%{word[:60]}%"
            where.append(
                "(lower(name) LIKE ? OR lower(description) LIKE ? OR lower(usage) LIKE ?"
                " OR lower(tags) LIKE ?)"
            )
            args += [like, like, like, like]
        sql = f"SELECT {_SUMMARY_COLUMNS} FROM agent_tools"  # noqa: S608  # nosec B608
        if where:
            sql += " WHERE " + " AND ".join(where)
        rows = [r for r in (_row(x) for x in self.db.all(sql, tuple(args))) if r]
        rows.sort(
            key=lambda t: (
                t["origin_target_id"] != target_id and t["target_id"] != target_id,
                -(t["ok_count"] or 0),
                -(t["uses"] or 0),
                t["name"],
            )
        )
        return rows[:limit] if limit else rows

    def versions(self, tool_id: str) -> list[dict[str, Any]]:
        return self.db.all(
            "SELECT tool_id, version, description, language, target_id, run_id, saved_by,"
            " created_at FROM agent_tool_versions WHERE tool_id = ? ORDER BY version DESC",
            (tool_id,),
        )

    def version(self, tool_id: str, version: int) -> dict[str, Any] | None:
        return self.db.one(
            "SELECT * FROM agent_tool_versions WHERE tool_id = ? AND version = ?",
            (tool_id, version),
        )

    def target_names(self, tools: list[dict[str, Any]]) -> dict[str, str]:
        ids = sorted(
            {i for t in tools for i in (t.get("origin_target_id"), t.get("target_id")) if i}
        )
        if not ids:
            return {}
        marks = ", ".join("?" for _ in ids)
        rows = self.db.all(
            f"SELECT id, name FROM targets WHERE id IN ({marks})",  # noqa: S608  # nosec B608
            tuple(ids),
        )
        return {r["id"]: r["name"] for r in rows}

    # -- writes ---------------------------------------------------------------

    def save(
        self,
        *,
        name: str,
        description: str,
        language: str,
        source: str,
        usage: str = "",
        tags: Any = None,
        based_on: str = "",
        target_id: str | None,
        run_id: str | None,
        agent: str,
    ) -> dict[str, Any]:
        """Create the tool or add a new version of it. Raises ToolError on bad input."""
        clean = norm_name(name)
        if not NAME_RE.match(clean):
            raise ToolError(
                "name must be 2-48 characters: lowercase letters, digits, _ or -, "
                "starting with a letter (e.g. 'jwt_none_forge')"
            )
        language = str(language or "").strip().lower()
        if language not in LANGUAGES:
            raise ToolError(f"language must be one of: {', '.join(LANGUAGES)}")
        description = str(description or "").strip()
        if not description:
            raise ToolError("describe what the tool does and when to use it")
        source = str(source or "")
        if not source.strip():
            raise ToolError("source is empty")
        if len(source.encode("utf-8")) > MAX_SOURCE:
            raise ToolError(f"source is larger than {MAX_SOURCE // 1024} KB")
        description = description[:MAX_DESCRIPTION]
        usage = str(usage or "").strip()[:MAX_USAGE]
        tag_list = _tags(tags)
        parent = norm_name(based_on) if based_on else ""
        if parent == clean:
            parent = ""
        if parent and self.by_name(parent) is None:
            raise ToolError(f"based_on: no tool named {parent!r} in the library")
        agent = str(agent or "agent")[:80]
        stamp = now()
        with self.db.transaction():
            current = self.db.one("SELECT * FROM agent_tools WHERE name = ?", (clean,))
            if current is None:
                if self.count() >= MAX_TOOLS:
                    raise ToolError(
                        f"the library is full ({MAX_TOOLS} tools); ask the operator to "
                        "delete unused tools, or improve an existing tool instead"
                    )
                tool_id = new_id("tool")
                version = 1
                self.db.execute(
                    "INSERT INTO agent_tools(id, name, description, language, usage, tags,"
                    " source, version, based_on, enabled, origin_target_id, origin_run_id,"
                    " created_by, target_id, run_id, updated_by, created_at, updated_at)"
                    " VALUES(?, ?, ?, ?, ?, ?, ?, 1, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        tool_id,
                        clean,
                        description,
                        language,
                        usage,
                        json.dumps(tag_list),
                        source,
                        parent,
                        target_id,
                        run_id,
                        agent,
                        target_id,
                        run_id,
                        agent,
                        stamp,
                        stamp,
                    ),
                )
            else:
                tool_id = current["id"]
                if (
                    current["source"] == source
                    and current["description"] == description
                    and current["usage"] == usage
                    and current["language"] == language
                ):
                    tool = self.get(tool_id)
                    assert tool is not None
                    return {**tool, "created": False, "unchanged": True}
                version = int(current["version"]) + 1
                self.db.execute(
                    "UPDATE agent_tools SET description = ?, language = ?, usage = ?, tags = ?,"
                    " source = ?, version = ?, target_id = ?, run_id = ?, updated_by = ?,"
                    " updated_at = ? WHERE id = ?",
                    (
                        description,
                        language,
                        usage,
                        json.dumps(tag_list),
                        source,
                        version,
                        target_id,
                        run_id,
                        agent,
                        stamp,
                        tool_id,
                    ),
                )
            self.db.execute(
                "INSERT INTO agent_tool_versions(tool_id, version, description, usage, source,"
                " language, target_id, run_id, saved_by, created_at)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    tool_id,
                    version,
                    description,
                    usage,
                    source,
                    language,
                    target_id,
                    run_id,
                    agent,
                    stamp,
                ),
            )
        tool = self.get(tool_id)
        assert tool is not None
        return {**tool, "created": version == 1, "unchanged": False}

    def record_use(self, tool_id: str, *, ok: bool, agent: str) -> None:
        with self.db.transaction():
            self.db.execute(
                "UPDATE agent_tools SET uses = uses + 1, ok_count = ok_count + ?,"
                " fail_count = fail_count + ?, last_used_at = ?, last_used_by = ? WHERE id = ?",
                (1 if ok else 0, 0 if ok else 1, now(), str(agent or "")[:80], tool_id),
            )

    def set_enabled(self, tool_id: str, enabled: bool) -> dict[str, Any] | None:
        with self.db.transaction():
            self.db.execute(
                "UPDATE agent_tools SET enabled = ? WHERE id = ?", (1 if enabled else 0, tool_id)
            )
        return self.get(tool_id)

    def delete(self, tool_id: str) -> bool:
        with self.db.transaction():
            self.db.execute("DELETE FROM agent_tool_versions WHERE tool_id = ?", (tool_id,))
            return self.db.execute("DELETE FROM agent_tools WHERE id = ?", (tool_id,)) > 0


def _short(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def agent_line(tool: dict[str, Any], names: dict[str, str]) -> str:
    """One compact line per tool for list_tools (keeps the agent's context small)."""
    origin = names.get(tool.get("origin_target_id") or "", "another target")
    variant = f", variant of {tool['based_on']}" if tool.get("based_on") else ""
    return (
        f"{tool['name']} v{tool.get('version') or 1} [{tool['language']}{variant}]: "
        f"{_short(tool['description'], 160)} | usage: {_short(tool.get('usage') or '-', 120)}"
        f" | worked {tool.get('ok_count') or 0}/{tool.get('uses') or 0} | from {origin}"
    )


def agent_view(
    tool: dict[str, Any], names: dict[str, str], *, source: bool = False
) -> dict[str, Any]:
    """What an agent sees of a tool (no internal ids it can't use)."""
    total = tool.get("uses") or 0
    view: dict[str, Any] = {
        "name": tool["name"],
        "description": tool["description"],
        "language": tool["language"],
        "usage": tool.get("usage") or "",
        "tags": tool.get("tags") or [],
        "version": tool.get("version"),
        "based_on": tool.get("based_on") or None,
        "made_by": tool.get("created_by"),
        "made_on_target": names.get(tool.get("origin_target_id") or "", "another target"),
        "uses": total,
        "succeeded": tool.get("ok_count") or 0,
        "failed": tool.get("fail_count") or 0,
    }
    if source:
        view["source"] = tool.get("source", "")
    return view


__all__ = [
    "EXTENSIONS",
    "LANGUAGES",
    "LIST_LIMIT",
    "MAX_SOURCE",
    "MAX_TOOLS",
    "ToolError",
    "ToolLibrary",
    "agent_line",
    "agent_view",
    "norm_name",
]
