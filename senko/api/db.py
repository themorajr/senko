"""SQLite storage for Senko (settings, projects, runs)."""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from pathlib import Path


_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
    id             TEXT PRIMARY KEY,
    tenant_id      TEXT,
    name           TEXT NOT NULL,
    scope          TEXT NOT NULL,
    exclude_list   TEXT NOT NULL,
    guard_template TEXT NOT NULL,
    run_level      TEXT NOT NULL,
    goal           TEXT,
    model          TEXT NOT NULL,
    notes          TEXT,
    created_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    status      TEXT NOT NULL,
    max_turns   INTEGER NOT NULL,
    model       TEXT NOT NULL,
    run_name    TEXT,
    handle      TEXT,
    exit_code   INTEGER,
    error       TEXT,
    created_at  TEXT NOT NULL,
    started_at  TEXT,
    ended_at    TEXT
);
CREATE INDEX IF NOT EXISTS runs_project ON runs(project_id);
"""

_PROJECT_JSON = ("scope", "exclude_list")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        self._conn.close()

    # -- settings ---------------------------------------------------------

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self._conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)),
            )

    # -- projects ---------------------------------------------------------

    @staticmethod
    def _project(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        for key in _PROJECT_JSON:
            data[key] = json.loads(data[key])
        data["exclude"] = data.pop("exclude_list")
        return data

    def create_project(self, data: dict[str, Any]) -> dict[str, Any]:
        project_id = new_id("prj")
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO projects(id, tenant_id, name, scope, exclude_list, guard_template,"
                " run_level, goal, model, notes, created_at)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    project_id,
                    data.get("tenant_id"),
                    data["name"],
                    json.dumps(data["scope"]),
                    json.dumps(data.get("exclude") or []),
                    data["guard_template"],
                    data["run_level"],
                    data.get("goal"),
                    data["model"],
                    data.get("notes"),
                    now(),
                ),
            )
        project = self.get_project(project_id)
        assert project is not None
        return project

    def get_project(self, project_id: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        return self._project(row) if row else None

    def list_projects(self) -> list[dict[str, Any]]:
        rows = self._conn.execute("SELECT * FROM projects ORDER BY created_at DESC").fetchall()
        return [self._project(r) for r in rows]

    def delete_project(self, project_id: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
        return cur.rowcount > 0

    # -- runs -------------------------------------------------------------

    def create_run(self, project_id: str, *, max_turns: int, model: str) -> dict[str, Any]:
        run_id = new_id("run")
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO runs(id, project_id, status, max_turns, model, created_at)"
                " VALUES(?, ?, 'queued', ?, ?, ?)",
                (run_id, project_id, max_turns, model, now()),
            )
        run = self.get_run(run_id)
        assert run is not None
        return run

    def update_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE runs SET {cols} WHERE id = ?", (*fields.values(), run_id))  # noqa: S608  # nosec B608

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def list_runs(self, project_id: str | None = None) -> list[dict[str, Any]]:
        if project_id:
            rows = self._conn.execute(
                "SELECT * FROM runs WHERE project_id = ? ORDER BY created_at DESC", (project_id,)
            ).fetchall()
        else:
            rows = self._conn.execute("SELECT * FROM runs ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]
