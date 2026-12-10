"""SQLite storage for Senko: settings, tenants, targets and runs.

A tenant is one client (e.g. "Kaolat Inc"). A tenant owns targets; a target is
what gets tested (normally one asset, optionally a bulk list) and keeps its
scope, exclusions, guard template, run level and model. Each run belongs to a
target and caches a compact copy of its findings for the dashboards.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from senko.api.auth import load_auth, public_auth


if TYPE_CHECKING:
    from pathlib import Path


SCHEMA_VERSION = 7

_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tenants (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    contact     TEXT,
    notes       TEXT,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS targets (
    id             TEXT PRIMARY KEY,
    tenant_id      TEXT NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    name           TEXT NOT NULL,
    scope          TEXT NOT NULL,
    exclude_list   TEXT NOT NULL,
    guard_template TEXT NOT NULL,
    run_level      TEXT NOT NULL,
    goal           TEXT,
    model          TEXT NOT NULL,
    notes          TEXT,
    bulk           INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    llm_profile_id TEXT,
    budget_usd     REAL NOT NULL DEFAULT 0,
    auth           TEXT NOT NULL DEFAULT '{}',
    whitebox       INTEGER NOT NULL DEFAULT 0,
    source_dir     TEXT NOT NULL DEFAULT '',
    source_read_only INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS targets_tenant ON targets(tenant_id);
CREATE TABLE IF NOT EXISTS runs (
    id          TEXT PRIMARY KEY,
    target_id   TEXT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    status      TEXT NOT NULL,
    max_turns   INTEGER NOT NULL,
    model       TEXT NOT NULL,
    run_name    TEXT,
    handle      TEXT,
    exit_code   INTEGER,
    error       TEXT,
    findings    TEXT NOT NULL DEFAULT '[]',
    created_at  TEXT NOT NULL,
    started_at  TEXT,
    ended_at    TEXT,
    llm_profile TEXT,
    budget_usd  REAL NOT NULL DEFAULT 0,
    cost_usd    REAL
);
CREATE INDEX IF NOT EXISTS runs_target ON runs(target_id);
"""

_TARGET_JSON = ("scope", "exclude_list")
FINDING_FIELDS = ("id", "title", "severity", "cvss", "target", "endpoint", "method", "timestamp")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def compact_findings(vulns: list[Any]) -> list[dict[str, Any]]:
    """The small per-finding record cached on a run for lists and charts."""
    out = []
    for vuln in vulns:
        if isinstance(vuln, dict):
            item = {k: vuln.get(k) for k in FINDING_FIELDS}
            item["severity"] = str(item["severity"] or "info").lower().strip()
            out.append(item)
    return out


def _whitebox_values(data: dict[str, Any]) -> tuple[int, str, int]:
    return (
        int(bool(data.get("whitebox"))),
        str(data.get("source_dir") or ""),
        int(bool(data.get("source_read_only", True))),
    )


class Store:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # One connection is shared by the request threads and the run poller, so every
        # statement (reads too) goes through this lock: a sqlite3 connection used by
        # two threads at once returns garbled rows or raises InterfaceError.
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._migrate()
        self._conn.execute("PRAGMA foreign_keys = ON")

    def close(self) -> None:
        self._conn.close()

    def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, args).fetchall()

    def _one(self, sql: str, args: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        with self._lock:
            row: sqlite3.Row | None = self._conn.execute(sql, args).fetchone()
            return row

    # -- schema -------------------------------------------------------------

    def _tables(self) -> set[str]:
        rows = self._conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        return {r["name"] for r in rows}

    def _migrate(self) -> None:
        conn = self._conn
        legacy = "projects" in self._tables()
        if legacy:
            # v0.2 databases: projects become targets of a "Default" tenant.
            conn.execute("ALTER TABLE runs RENAME TO runs_v2")
        conn.executescript(_SCHEMA)
        if legacy:
            with conn:
                projects = conn.execute("SELECT * FROM projects").fetchall()
                tenant_id = None
                if projects:
                    tenant_id = new_id("tnt")
                    conn.execute(
                        "INSERT INTO tenants(id, name, created_at) VALUES(?, 'Default', ?)",
                        (tenant_id, now()),
                    )
                for p in projects:
                    conn.execute(
                        "INSERT INTO targets(id, tenant_id, name, scope, exclude_list,"
                        " guard_template, run_level, goal, model, notes, bulk, created_at)"
                        " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            p["id"],
                            tenant_id,
                            p["name"],
                            p["scope"],
                            p["exclude_list"],
                            p["guard_template"],
                            p["run_level"],
                            p["goal"],
                            p["model"],
                            p["notes"],
                            int(len(json.loads(p["scope"])) > 1),
                            p["created_at"],
                        ),
                    )
                conn.execute(
                    "INSERT INTO runs(id, target_id, status, max_turns, model, run_name, handle,"
                    " exit_code, error, created_at, started_at, ended_at)"
                    " SELECT id, project_id, status, max_turns, model, run_name, handle,"
                    " exit_code, error, created_at, started_at, ended_at FROM runs_v2"
                )
                conn.execute("DROP TABLE runs_v2")
                conn.execute("DROP TABLE projects")
        # v3 -> v4: LLM profile per target, profile name recorded per run.
        # v4 -> v5: USD budget per target and run, spend per run.
        # v5 -> v6: Target Authentication (JSON with write-only secrets).
        for table, column, decl in (
            ("targets", "llm_profile_id", "TEXT"),
            ("runs", "llm_profile", "TEXT"),
            ("targets", "budget_usd", "REAL NOT NULL DEFAULT 0"),
            ("runs", "budget_usd", "REAL NOT NULL DEFAULT 0"),
            ("runs", "cost_usd", "REAL"),
            ("targets", "auth", "TEXT NOT NULL DEFAULT '{}'"),
            # v7 (STEP 6D): whitebox targets scan a source folder too.
            ("targets", "whitebox", "INTEGER NOT NULL DEFAULT 0"),
            ("targets", "source_dir", "TEXT NOT NULL DEFAULT ''"),
            ("targets", "source_read_only", "INTEGER NOT NULL DEFAULT 1"),
        ):
            cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            if column not in cols:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        # Parallel steps bump the version too: never lower it.
        current = int(conn.execute("PRAGMA user_version").fetchone()[0])
        conn.execute(f"PRAGMA user_version = {max(current, SCHEMA_VERSION)}")

    # -- settings -------------------------------------------------------------

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self._one("SELECT value FROM settings WHERE key = ?", (key,))
        return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, json.dumps(value)),
            )

    # -- tenants --------------------------------------------------------------

    def create_tenant(self, data: dict[str, Any]) -> dict[str, Any]:
        tenant_id = new_id("tnt")
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO tenants(id, name, contact, notes, created_at) VALUES(?, ?, ?, ?, ?)",
                (tenant_id, data["name"], data.get("contact"), data.get("notes"), now()),
            )
        tenant = self.get_tenant(tenant_id)
        assert tenant is not None
        return tenant

    def update_tenant(self, tenant_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE tenants SET name = ?, contact = ?, notes = ? WHERE id = ?",
                (data["name"], data.get("contact"), data.get("notes"), tenant_id),
            )
        return self.get_tenant(tenant_id)

    def get_tenant(self, tenant_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM tenants WHERE id = ?", (tenant_id,))
        return dict(row) if row else None

    def list_tenants(self) -> list[dict[str, Any]]:
        rows = self._all("SELECT * FROM tenants ORDER BY name COLLATE NOCASE")
        return [dict(r) for r in rows]

    def delete_tenant(self, tenant_id: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM tenants WHERE id = ?", (tenant_id,))
        return cur.rowcount > 0

    # -- targets --------------------------------------------------------------

    @staticmethod
    def _target(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        for key in _TARGET_JSON:
            data[key] = json.loads(data[key])
        data["exclude"] = data.pop("exclude_list")
        data["bulk"] = bool(data["bulk"])
        # Secrets stay in the database: read them with get_target_auth().
        data["auth"] = public_auth(load_auth(data.get("auth")))
        data["whitebox"] = bool(data.get("whitebox"))
        data["source_read_only"] = bool(data.get("source_read_only", 1))
        return data

    def create_target(self, tenant_id: str, data: dict[str, Any]) -> dict[str, Any]:
        target_id = new_id("tgt")
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO targets(id, tenant_id, name, scope, exclude_list, guard_template,"
                " run_level, goal, model, notes, bulk, created_at, llm_profile_id, budget_usd,"
                " whitebox, source_dir, source_read_only)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    target_id,
                    tenant_id,
                    data["name"],
                    json.dumps(data["scope"]),
                    json.dumps(data.get("exclude") or []),
                    data["guard_template"],
                    data["run_level"],
                    data.get("goal"),
                    data["model"],
                    data.get("notes"),
                    int(bool(data.get("bulk"))),
                    now(),
                    data.get("llm_profile_id"),
                    float(data.get("budget_usd") or 0),
                    *_whitebox_values(data),
                ),
            )
        target = self.get_target(target_id)
        assert target is not None
        return target

    def update_target(self, target_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE targets SET name = ?, scope = ?, exclude_list = ?, guard_template = ?,"
                " run_level = ?, goal = ?, model = ?, notes = ?, bulk = ?, llm_profile_id = ?,"
                " budget_usd = ?, whitebox = ?, source_dir = ?, source_read_only = ?"
                " WHERE id = ?",
                (
                    data["name"],
                    json.dumps(data["scope"]),
                    json.dumps(data.get("exclude") or []),
                    data["guard_template"],
                    data["run_level"],
                    data.get("goal"),
                    data["model"],
                    data.get("notes"),
                    int(bool(data.get("bulk"))),
                    data.get("llm_profile_id"),
                    float(data.get("budget_usd") or 0),
                    *_whitebox_values(data),
                    target_id,
                ),
            )
        return self.get_target(target_id)

    def get_target_auth(self, target_id: str) -> dict[str, Any]:
        """The target's full authentication settings, secrets included."""
        row = self._one("SELECT auth FROM targets WHERE id = ?", (target_id,))
        return load_auth(row["auth"] if row else None)

    def set_target_auth(self, target_id: str, auth: dict[str, Any]) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE targets SET auth = ? WHERE id = ?", (json.dumps(auth), target_id)
            )

    def get_target(self, target_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM targets WHERE id = ?", (target_id,))
        return self._target(row) if row else None

    def list_targets(self, tenant_id: str | None = None) -> list[dict[str, Any]]:
        if tenant_id is None:
            rows = self._all("SELECT * FROM targets ORDER BY created_at DESC")
        else:
            rows = self._all(
                "SELECT * FROM targets WHERE tenant_id = ? ORDER BY created_at DESC", (tenant_id,)
            )
        return [self._target(r) for r in rows]

    def delete_target(self, target_id: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM targets WHERE id = ?", (target_id,))
        return cur.rowcount > 0

    # -- runs -----------------------------------------------------------------

    @staticmethod
    def _run(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["findings"] = json.loads(data["findings"] or "[]")
        return data

    def create_run(
        self,
        target_id: str,
        *,
        max_turns: int,
        model: str,
        llm_profile: str | None = None,
        budget_usd: float = 0,
    ) -> dict[str, Any]:
        run_id = new_id("run")
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO runs(id, target_id, status, max_turns, model, created_at, llm_profile,"
                " budget_usd) VALUES(?, ?, 'queued', ?, ?, ?, ?, ?)",
                (run_id, target_id, max_turns, model, now(), llm_profile, budget_usd),
            )
        run = self.get_run(run_id)
        assert run is not None
        return run

    def update_run(self, run_id: str, **fields: Any) -> None:
        if not fields:
            return
        if "findings" in fields:
            fields["findings"] = json.dumps(fields["findings"])
        cols = ", ".join(f"{k} = ?" for k in fields)
        with self._lock, self._conn:
            self._conn.execute(f"UPDATE runs SET {cols} WHERE id = ?", (*fields.values(), run_id))  # noqa: S608  # nosec B608

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM runs WHERE id = ?", (run_id,))
        return self._run(row) if row else None

    def list_runs(
        self, *, target_id: str | None = None, tenant_id: str | None = None
    ) -> list[dict[str, Any]]:
        sql = "SELECT runs.* FROM runs JOIN targets ON targets.id = runs.target_id"
        args: tuple[str, ...] = ()
        if target_id is not None:
            sql += " WHERE runs.target_id = ?"
            args = (target_id,)
        elif tenant_id is not None:
            sql += " WHERE targets.tenant_id = ?"
            args = (tenant_id,)
        rows = self._all(sql + " ORDER BY runs.created_at DESC", args)
        return [self._run(r) for r in rows]
