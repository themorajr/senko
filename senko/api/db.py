"""Storage for Senko: settings, tenants, targets, runs and the run Blackboard.

PostgreSQL when ``SENKO_DATABASE_URL`` is set (Docker Compose, since v0.7.0),
otherwise one SQLite file (``senko serve`` on a laptop, tests); see
``senko/api/database.py``. On the first start with PostgreSQL, an existing
``senko.db`` is copied in once and renamed to ``senko.db.migrated``.

A tenant is one client (e.g. "Kaolat Inc"). A tenant owns targets; a target is
what gets tested (normally one asset, optionally a bulk list) and keeps its
scope, exclusions, guard template, run level and model. Each run belongs to a
target and caches a compact copy of its findings for the dashboards.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from senko.api.auth import load_auth, public_auth
from senko.api.database import Database, safe_url
from senko.api.secretbox import SECRET_SETTINGS, SecretBox, SecretError
from strix.core.safe_json import loads_clean


if TYPE_CHECKING:
    from pathlib import Path


logger = logging.getLogger(__name__)

SCHEMA_VERSION = 21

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
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS finding_states (
    target_id  TEXT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    fkey       TEXT NOT NULL,
    status     TEXT NOT NULL,
    note       TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (target_id, fkey)
);
"""

# STEP 7A Blackboard: the shared board of a run in blackboard mode. A task is one
# unit of work for one worker (one engine process, fresh context); every task that
# ran ends with exactly one handoff. Facts (what is known about the target) and
# findings (vulnerabilities, deduplicated by endpoint + parameter + class) feed the
# planner; artifacts index the raw worker logs on disk so workers can search them.
# JSON lists/objects are stored as TEXT on both backends.
_BOARD_SCHEMA = """
CREATE TABLE IF NOT EXISTS bb_tasks (
    id              TEXT PRIMARY KEY,
    run_id          TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    parent_id       TEXT,
    from_handoff_id TEXT,
    role            TEXT NOT NULL,
    title           TEXT NOT NULL,
    objective       TEXT NOT NULL,
    prerequisites   TEXT NOT NULL DEFAULT '[]',
    status          TEXT NOT NULL,
    priority        INTEGER NOT NULL DEFAULT 50,
    turn_budget     INTEGER NOT NULL,
    turns_used      INTEGER NOT NULL DEFAULT 0,
    cost_usd        REAL,
    created_by      TEXT NOT NULL,
    note            TEXT,
    handle          TEXT,
    token           TEXT,
    exit_code       INTEGER,
    created_at      TEXT NOT NULL,
    started_at      TEXT,
    ended_at        TEXT
);
CREATE INDEX IF NOT EXISTS bb_tasks_run ON bb_tasks(run_id);
CREATE TABLE IF NOT EXISTS bb_handoffs (
    id           TEXT PRIMARY KEY,
    run_id       TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    task_id      TEXT NOT NULL UNIQUE,
    status       TEXT NOT NULL,
    summary      TEXT NOT NULL,
    tried        TEXT NOT NULL DEFAULT '[]',
    next_steps   TEXT NOT NULL DEFAULT '[]',
    blocker      TEXT,
    facts        TEXT NOT NULL DEFAULT '[]',
    findings     TEXT NOT NULL DEFAULT '[]',
    artifact_ids TEXT NOT NULL DEFAULT '[]',
    source       TEXT NOT NULL,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS bb_handoffs_run ON bb_handoffs(run_id);
CREATE TABLE IF NOT EXISTS bb_facts (
    id          TEXT PRIMARY KEY,
    run_id      TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    task_id     TEXT,
    kind        TEXT NOT NULL,
    key         TEXT NOT NULL,
    value       TEXT NOT NULL,
    detail      TEXT,
    artifact_id TEXT,
    seen        INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL,
    UNIQUE (run_id, kind, key)
);
CREATE TABLE IF NOT EXISTS bb_findings (
    id          TEXT PRIMARY KEY,
    run_id      TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    task_id     TEXT,
    dedup_key   TEXT NOT NULL,
    title       TEXT NOT NULL,
    vuln_class  TEXT NOT NULL,
    endpoint    TEXT,
    parameter   TEXT,
    method      TEXT,
    severity    TEXT NOT NULL,
    status      TEXT NOT NULL,
    summary     TEXT,
    report_ref  TEXT,
    artifact_id TEXT,
    seen        INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    UNIQUE (run_id, dedup_key)
);
CREATE TABLE IF NOT EXISTS bb_artifacts (
    id         TEXT PRIMARY KEY,
    run_id     TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    task_id    TEXT,
    kind       TEXT NOT NULL,
    title      TEXT NOT NULL,
    path       TEXT NOT NULL,
    size       INTEGER NOT NULL DEFAULT 0,
    content    TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS bb_artifacts_run ON bb_artifacts(run_id);
CREATE TABLE IF NOT EXISTS bb_events (
    id         TEXT PRIMARY KEY,
    run_id     TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    actor      TEXT NOT NULL,
    kind       TEXT NOT NULL,
    summary    TEXT NOT NULL,
    detail     TEXT NOT NULL DEFAULT '{}',
    cost_usd   REAL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS bb_events_run ON bb_events(run_id);
CREATE TABLE IF NOT EXISTS bb_decisions (
    id             TEXT PRIMARY KEY,
    run_id         TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    kind           TEXT NOT NULL,
    question       TEXT NOT NULL,
    options        TEXT NOT NULL DEFAULT '[]',
    default_option TEXT NOT NULL,
    status         TEXT NOT NULL,
    answer         TEXT,
    answered_by    TEXT,
    handled        INTEGER NOT NULL DEFAULT 0,
    detail         TEXT NOT NULL DEFAULT '{}',
    expires_at     TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    answered_at    TEXT
);
CREATE INDEX IF NOT EXISTS bb_decisions_run ON bb_decisions(run_id);
CREATE TABLE IF NOT EXISTS bb_hypotheses (
    id         TEXT PRIMARY KEY,
    run_id     TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    title      TEXT NOT NULL,
    hkey       TEXT NOT NULL,
    rationale  TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL DEFAULT 'open',
    reason     TEXT NOT NULL DEFAULT '',
    task_ids   TEXT NOT NULL DEFAULT '[]',
    reopened   INTEGER NOT NULL DEFAULT 0,
    created_by TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    closed_at  TEXT
);
CREATE INDEX IF NOT EXISTS bb_hypotheses_run ON bb_hypotheses(run_id)
"""

# Tool library (v13): scripts agents saved to reuse. One library for every target:
# a tool remembers the target it was made on (origin) but every mission can run it.
# Each save is a new version; older sources stay in agent_tool_versions.
_TOOLS_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_tools (
    id               TEXT PRIMARY KEY,
    name             TEXT NOT NULL UNIQUE,
    description      TEXT NOT NULL,
    language         TEXT NOT NULL,
    usage            TEXT NOT NULL DEFAULT '',
    tags             TEXT NOT NULL DEFAULT '[]',
    source           TEXT NOT NULL,
    version          INTEGER NOT NULL DEFAULT 1,
    based_on         TEXT NOT NULL DEFAULT '',
    enabled          INTEGER NOT NULL DEFAULT 1,
    origin_target_id TEXT REFERENCES targets(id) ON DELETE SET NULL,
    origin_run_id    TEXT,
    created_by       TEXT NOT NULL DEFAULT '',
    target_id        TEXT REFERENCES targets(id) ON DELETE SET NULL,
    run_id           TEXT,
    updated_by       TEXT NOT NULL DEFAULT '',
    uses             INTEGER NOT NULL DEFAULT 0,
    ok_count         INTEGER NOT NULL DEFAULT 0,
    fail_count       INTEGER NOT NULL DEFAULT 0,
    last_used_at     TEXT,
    last_used_by     TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS agent_tool_versions (
    tool_id     TEXT NOT NULL REFERENCES agent_tools(id) ON DELETE CASCADE,
    version     INTEGER NOT NULL,
    description TEXT NOT NULL,
    usage       TEXT NOT NULL DEFAULT '',
    source      TEXT NOT NULL,
    language    TEXT NOT NULL,
    target_id   TEXT,
    run_id      TEXT,
    saved_by    TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    PRIMARY KEY (tool_id, version)
)
"""

# Finding evidence (v16, v0.9.0e): requests and responses that prove a finding,
# snapshotted by the engine (or attached by the operator) and copied into
# <data>/evidence/<sha[:2]>/<sha256>.json. Rows keep no foreign key to the run, so a
# run delete keeps them; ``removed_at`` hides a row (its blob is kept, immutable).
# ``owner_run_id`` + ``run_finding`` name the finding in a run's findings list (a
# verify run's evidence belongs to its parent run); ``fkey`` is its fingerprint.
_EVIDENCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS finding_evidence (
    id           TEXT PRIMARY KEY,
    target_id    TEXT NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    run_id       TEXT NOT NULL,
    owner_run_id TEXT NOT NULL,
    run_finding  TEXT NOT NULL DEFAULT '',
    finding_id   TEXT NOT NULL DEFAULT '',
    fkey         TEXT NOT NULL DEFAULT '',
    role         TEXT NOT NULL,
    request_id   TEXT NOT NULL,
    method       TEXT NOT NULL DEFAULT '',
    url          TEXT NOT NULL DEFAULT '',
    status       INTEGER,
    sha256       TEXT NOT NULL,
    note         TEXT NOT NULL DEFAULT '',
    agent        TEXT NOT NULL DEFAULT '',
    source       TEXT NOT NULL DEFAULT '',
    dedup        TEXT NOT NULL UNIQUE,
    created_at   TEXT NOT NULL,
    removed_at   TEXT
);
CREATE INDEX IF NOT EXISTS finding_evidence_key ON finding_evidence(target_id, fkey);
CREATE INDEX IF NOT EXISTS finding_evidence_run ON finding_evidence(owner_run_id)
"""

# Full-text search over the indexed worker logs. URL and path punctuation is split
# into words first, so "/bank/login" is found by "bank login" (see Board.search).
_PG_FTS = """
ALTER TABLE bb_artifacts ADD COLUMN IF NOT EXISTS tsv tsvector
    GENERATED ALWAYS AS (to_tsvector('simple',
        regexp_replace(title || ' ' || content, '[/._:=?&#@-]+', ' ', 'g'))) STORED;
CREATE INDEX IF NOT EXISTS bb_artifacts_tsv ON bb_artifacts USING GIN (tsv)
"""
_SQLITE_FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS bb_artifacts_fts USING fts5(
    title, content, artifact_id UNINDEXED, run_id UNINDEXED, tokenize = 'unicode61'
)
"""

# Columns added after a table was first created: (table, column, declaration).
_ADDED_COLUMNS = (
    # v3 -> v4: LLM profile per target, profile name recorded per run.
    ("targets", "llm_profile_id", "TEXT"),
    ("runs", "llm_profile", "TEXT"),
    # v4 -> v5: USD budget per target and run, spend per run.
    ("targets", "budget_usd", "REAL NOT NULL DEFAULT 0"),
    ("runs", "budget_usd", "REAL NOT NULL DEFAULT 0"),
    ("runs", "cost_usd", "REAL"),
    # v5 -> v6: Target Authentication (JSON with write-only secrets).
    ("targets", "auth", "TEXT NOT NULL DEFAULT '{}'"),
    # v7 (STEP 6D): whitebox targets scan a source folder too.
    ("targets", "whitebox", "INTEGER NOT NULL DEFAULT 0"),
    ("targets", "source_dir", "TEXT NOT NULL DEFAULT ''"),
    ("targets", "source_read_only", "INTEGER NOT NULL DEFAULT 1"),
    # v8 (STEP 7A): a run is classic Strix ("strix") or a Blackboard mission.
    ("runs", "mode", "TEXT NOT NULL DEFAULT 'strix'"),
    # v9 (STEP 7B): the mission's turn budget (Main can extend it), planner bookkeeping.
    ("runs", "board_turns", "INTEGER NOT NULL DEFAULT 0"),
    ("bb_handoffs", "planned", "INTEGER NOT NULL DEFAULT 0"),
    # v10 (STEP 7B-2): workers the Planner may run at once in a mission (1-8).
    ("targets", "max_workers", "INTEGER NOT NULL DEFAULT 3"),
    # v11 (STEP 7C-1): test window per target, why a run is paused.
    ("targets", "test_window", "TEXT NOT NULL DEFAULT '{}'"),
    ("runs", "pause_reason", "TEXT NOT NULL DEFAULT ''"),
    # v14 (v0.9.0a): on-demand Sentinel. A verify run checks one Grid finding of an
    # earlier run; the finding keeps the Sentinel's verdict.
    ("runs", "parent_run_id", "TEXT NOT NULL DEFAULT ''"),
    ("runs", "verify_finding_id", "TEXT NOT NULL DEFAULT ''"),
    ("bb_findings", "verdict", "TEXT NOT NULL DEFAULT ''"),
    ("bb_findings", "verdict_note", "TEXT NOT NULL DEFAULT ''"),
    ("bb_findings", "verify_run_id", "TEXT NOT NULL DEFAULT ''"),
    ("bb_findings", "verified_at", "TEXT"),
    # v15 (v0.9.0d): Striker pool. Cortex queues tasks on the Grid; the engine claims
    # them, spawns one Striker per task and keeps the claim alive with heartbeats.
    ("bb_tasks", "agent_id", "TEXT NOT NULL DEFAULT ''"),
    ("bb_tasks", "claimed_at", "TEXT"),
    ("bb_tasks", "heartbeat_at", "TEXT"),
    ("bb_tasks", "attempts", "INTEGER NOT NULL DEFAULT 0"),
    ("bb_tasks", "mutating", "INTEGER NOT NULL DEFAULT 0"),
    ("bb_tasks", "host", "TEXT NOT NULL DEFAULT ''"),
    ("bb_tasks", "skills", "TEXT NOT NULL DEFAULT '[]'"),
    ("bb_tasks", "retry_after", "TEXT"),
    ("targets", "spawn_mode", "TEXT NOT NULL DEFAULT 'pool'"),
    ("targets", "striker_turns", "INTEGER NOT NULL DEFAULT 60"),
    ("targets", "striker_minutes", "INTEGER NOT NULL DEFAULT 20"),
    ("runs", "spawn_mode", "TEXT NOT NULL DEFAULT ''"),
    # v17 (v0.9.0f): how loud the agents may be on the target.
    ("targets", "noise", "TEXT NOT NULL DEFAULT 'balanced'"),
    # v19 (v0.9.0h): backup LLM profile ids, in order, for failover.
    ("targets", "llm_fallbacks", "TEXT NOT NULL DEFAULT '[]'"),
    # v21: whitebox runs on the changed files only, compared with an earlier run.
    ("runs", "source_scope", "TEXT NOT NULL DEFAULT 'full'"),
    ("runs", "baseline_run_id", "TEXT NOT NULL DEFAULT ''"),
)

# Copy order for the one-time SQLite -> PostgreSQL migration (parents first).
MIGRATED_TABLES = (
    "settings",
    "tenants",
    "targets",
    "runs",
    "finding_states",
    "bb_tasks",
    "bb_handoffs",
    "bb_facts",
    "bb_findings",
    "bb_artifacts",
    "bb_events",
    "bb_decisions",
    "bb_hypotheses",
    "agent_tools",
    "agent_tool_versions",
    "finding_evidence",
)


def _pg(ddl: str) -> str:
    """SQLite DDL as PostgreSQL DDL (REAL is a 4-byte float there)."""
    return ddl.replace(" REAL", " DOUBLE PRECISION")


_TARGET_JSON = ("scope", "exclude_list", "test_window", "llm_fallbacks")
DEFAULT_MAX_WORKERS = 3
FINDING_FIELDS = (
    "id",
    "title",
    "severity",
    "cvss",
    "target",
    "endpoint",
    "method",
    "timestamp",
    "cwe",  # v0.9.0e: part of the finding fingerprint
    "parameter",
    "confidence",
)


def proof_basis(vuln: dict[str, Any]) -> str:
    """live = shown with recorded traffic, static = from source code only, else ''."""
    if vuln.get("http_exchange_ids"):
        return "live"
    if vuln.get("code_locations"):
        return "static"
    return ""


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
            item["proof_basis"] = proof_basis(vuln)
            if vuln.get("code_locations") and isinstance(vuln["code_locations"], list):
                first = vuln["code_locations"][0]
                if isinstance(first, dict):
                    item["code_locations"] = [{"file": str(first.get("file") or "")[:300]}]
            out.append(item)
    return out


def _whitebox_values(data: dict[str, Any]) -> tuple[int, str, int]:
    return (
        int(bool(data.get("whitebox"))),
        str(data.get("source_dir") or ""),
        int(bool(data.get("source_read_only", True))),
    )


SPAWN_MODES = ("pool", "cortex")  # v0.9.0d: who starts Strikers in a mission run
DEFAULT_STRIKER_TURNS = 60
DEFAULT_STRIKER_MINUTES = 20


def _bounded(value: Any, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(int(value or default), high))
    except (TypeError, ValueError):
        return default


NOISE_LEVELS = ("quiet", "balanced", "aggressive")  # v0.9.0f


MAX_FALLBACKS = 3  # v0.9.0h


def _fallbacks(data: dict[str, Any]) -> list[str]:
    """Backup LLM profile ids (v0.9.0h): unique, not the main profile, at most 3."""
    main = data.get("llm_profile_id")
    out: list[str] = []
    for item in data.get("llm_fallbacks") or []:
        pid = str(item or "").strip()[:64]
        if pid and pid != main and pid not in out:
            out.append(pid)
    return out[:MAX_FALLBACKS]


def _pool_values(data: dict[str, Any]) -> tuple[str, int, int, str, str]:
    """Spawn mode and per-Striker caps (v0.9.0d), noise profile (v0.9.0f) and backup
    LLM profiles (v0.9.0h) of a target."""
    mode = str(data.get("spawn_mode") or "pool")
    noise = str(data.get("noise") or "balanced")
    return (
        mode if mode in SPAWN_MODES else "pool",
        _bounded(data.get("striker_turns"), DEFAULT_STRIKER_TURNS, 10, 300),
        _bounded(data.get("striker_minutes"), DEFAULT_STRIKER_MINUTES, 3, 120),
        noise if noise in NOISE_LEVELS else "balanced",
        json.dumps(_fallbacks(data)),
    )


def _workers(data: dict[str, Any]) -> int:
    """Workers at once in a mission run (STEP 7B-2), 1-8, default 3."""
    try:
        return max(1, min(int(data.get("max_workers") or DEFAULT_MAX_WORKERS), 8))
    except (TypeError, ValueError):
        return DEFAULT_MAX_WORKERS


class Store:
    def __init__(self, path: Path, database_url: str | None = None) -> None:
        """``path``: the SQLite file; used unless ``database_url`` (PostgreSQL) is given."""
        self.path = path
        self.box = SecretBox.for_dir(path.parent)  # v0.9.0f: secrets sealed at rest
        self.db = Database(sqlite_path=path, url=database_url)
        self.fts = False
        self._migrate()
        self.seal_existing()
        if not self.db.postgres:
            self.db.execute("PRAGMA foreign_keys = ON")

    def close(self) -> None:
        self.db.close()

    def _all(self, sql: str, args: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return self.db.all(sql, args)

    def _one(self, sql: str, args: tuple[Any, ...] = ()) -> dict[str, Any] | None:
        return self.db.one(sql, args)

    # -- schema -------------------------------------------------------------

    def _migrate(self) -> None:
        db = self.db
        if db.postgres:
            with db.transaction():
                db.script(_pg(_SCHEMA))
                db.script(_pg(_BOARD_SCHEMA))
                db.script(_pg(_TOOLS_SCHEMA))
                db.script(_pg(_EVIDENCE_SCHEMA))
                for table, column, decl in _ADDED_COLUMNS:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {_pg(decl)}")
                db.script(_PG_FTS)
                self._bump_version()
            self.fts = True
            return
        legacy = "projects" in db.tables()
        if legacy:
            # v0.2 databases: projects become targets of a "Default" tenant.
            db.execute("ALTER TABLE runs RENAME TO runs_v2")
        db.script(_SCHEMA)
        if legacy:
            self._migrate_projects()
        db.script(_BOARD_SCHEMA)
        db.script(_TOOLS_SCHEMA)
        db.script(_EVIDENCE_SCHEMA)
        for table, column, decl in _ADDED_COLUMNS:
            if column not in db.columns(table):
                db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        if db.has_fts5():
            db.script(_SQLITE_FTS)
            self.fts = True
        self._bump_version()

    def _bump_version(self) -> None:
        # Parallel steps bump the version too: never lower it.
        if self.db.postgres:
            row = self.db.one("SELECT value FROM schema_meta WHERE key = 'version'")
            current = int(row["value"]) if row else 0
            self.db.execute(
                "INSERT INTO schema_meta(key, value) VALUES('version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(max(current, SCHEMA_VERSION)),),
            )
            return
        current = int(self.db.one("PRAGMA user_version")["user_version"])  # type: ignore[index]
        self.db.execute(f"PRAGMA user_version = {max(current, SCHEMA_VERSION)}")

    def schema_version(self) -> int:
        if self.db.postgres:
            row = self.db.one("SELECT value FROM schema_meta WHERE key = 'version'")
            return int(row["value"]) if row else 0
        return int(self.db.one("PRAGMA user_version")["user_version"])  # type: ignore[index]

    def _migrate_projects(self) -> None:
        db = self.db
        with db.transaction():
            projects = db.all("SELECT * FROM projects")
            tenant_id = None
            if projects:
                tenant_id = new_id("tnt")
                db.execute(
                    "INSERT INTO tenants(id, name, created_at) VALUES(?, 'Default', ?)",
                    (tenant_id, now()),
                )
            for p in projects:
                db.execute(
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
            db.execute(
                "INSERT INTO runs(id, target_id, status, max_turns, model, run_name, handle,"
                " exit_code, error, created_at, started_at, ended_at)"
                " SELECT id, project_id, status, max_turns, model, run_name, handle,"
                " exit_code, error, created_at, started_at, ended_at FROM runs_v2"
            )
            db.execute("DROP TABLE runs_v2")
            db.execute("DROP TABLE projects")

    def is_empty(self) -> bool:
        return not any(
            self.db.one(f"SELECT 1 AS x FROM {table} LIMIT 1")  # noqa: S608  # nosec B608
            for table in ("settings", "tenants", "targets", "runs")
        )

    def copy_from(self, source: Store) -> dict[str, int]:
        """Copy every row of ``source`` (an older SQLite store) into this one."""
        counts: dict[str, int] = {}
        with self.db.transaction():
            for table in MIGRATED_TABLES:
                wanted = self.db.columns(table) & source.db.columns(table)
                wanted.discard("tsv")
                cols = sorted(wanted)
                rows = source.db.all(f"SELECT {', '.join(cols)} FROM {table}")  # noqa: S608  # nosec B608
                marks = ", ".join("?" for _ in cols)
                sql = f"INSERT INTO {table}({', '.join(cols)}) VALUES({marks})"  # nosec B608
                for row in rows:
                    self.db.execute(sql, tuple(row[c] for c in cols))
                counts[table] = len(rows)
        if self.fts and not self.db.postgres:
            for art in self.db.all("SELECT id, run_id, title, content FROM bb_artifacts"):
                self.index_artifact(art)
        return counts

    def index_artifact(self, art: dict[str, Any]) -> None:
        """SQLite only: add an artifact to the FTS5 index (PostgreSQL indexes by itself)."""
        if self.db.postgres or not self.fts:
            return
        self.db.execute(
            "INSERT INTO bb_artifacts_fts(title, content, artifact_id, run_id) VALUES(?, ?, ?, ?)",
            (art["title"], art["content"], art["id"], art["run_id"]),
        )

    # -- settings -------------------------------------------------------------

    def get_setting(self, key: str, default: Any = None) -> Any:
        row = self._one("SELECT value FROM settings WHERE key = ?", (key,))
        if not row:
            return default
        try:
            return json.loads(self.box.open(row["value"], f"settings:{key}"))
        except SecretError:
            logger.error("setting %s cannot be opened with this secret key", key)  # noqa: TRY400
            return default

    def set_setting(self, key: str, value: Any) -> None:
        text = json.dumps(value)
        if key in SECRET_SETTINGS:
            text = self.box.seal(text, f"settings:{key}")
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, text),
            )

    def seal_existing(self) -> int:
        """Seal secrets stored in plain text before v0.9.0f; returns how many were sealed."""
        sealed = 0
        for key in sorted(SECRET_SETTINGS):
            row = self._one("SELECT value FROM settings WHERE key = ?", (key,))
            if row and not self.box.is_sealed(row["value"]):
                self.set_setting(key, json.loads(row["value"]))
                sealed += 1
        for row in self._all("SELECT id, auth FROM targets"):
            raw = row["auth"] or "{}"
            if not self.box.is_sealed(raw) and raw.strip() not in ("{}", ""):
                self.set_target_auth(row["id"], load_auth(raw))
                sealed += 1
        if sealed:
            logger.info("sealed %d stored secrets with the secret key", sealed)
        return sealed

    def _open_auth(self, target_id: str, raw: str | None) -> dict[str, Any]:
        try:
            return load_auth(self.box.open(raw or "{}", f"targets.auth:{target_id}"))
        except SecretError:
            logger.error("target %s auth cannot be opened with this secret key", target_id)  # noqa: TRY400
            return load_auth(None)

    # -- tenants --------------------------------------------------------------

    def create_tenant(self, data: dict[str, Any]) -> dict[str, Any]:
        tenant_id = new_id("tnt")
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO tenants(id, name, contact, notes, created_at) VALUES(?, ?, ?, ?, ?)",
                (tenant_id, data["name"], data.get("contact"), data.get("notes"), now()),
            )
        tenant = self.get_tenant(tenant_id)
        assert tenant is not None
        return tenant

    def update_tenant(self, tenant_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        with self.db.transaction():
            self.db.execute(
                "UPDATE tenants SET name = ?, contact = ?, notes = ? WHERE id = ?",
                (data["name"], data.get("contact"), data.get("notes"), tenant_id),
            )
        return self.get_tenant(tenant_id)

    def get_tenant(self, tenant_id: str) -> dict[str, Any] | None:
        row = self._one("SELECT * FROM tenants WHERE id = ?", (tenant_id,))
        return dict(row) if row else None

    def list_tenants(self) -> list[dict[str, Any]]:
        rows = self._all("SELECT * FROM tenants ORDER BY lower(name), name")
        return [dict(r) for r in rows]

    def delete_tenant(self, tenant_id: str) -> bool:
        with self.db.transaction():
            rowcount = self.db.execute("DELETE FROM tenants WHERE id = ?", (tenant_id,))
        return rowcount > 0

    # -- targets --------------------------------------------------------------

    def _target(self, row: dict[str, Any]) -> dict[str, Any]:
        data = dict(row)
        for key in _TARGET_JSON:
            data[key] = json.loads(data[key])
        data["exclude"] = data.pop("exclude_list")
        data["bulk"] = bool(data["bulk"])
        # Secrets stay in the database: read them with get_target_auth().
        data["auth"] = public_auth(self._open_auth(data["id"], data.get("auth")))
        data["whitebox"] = bool(data.get("whitebox"))
        data["source_read_only"] = bool(data.get("source_read_only", 1))
        return data

    def create_target(self, tenant_id: str, data: dict[str, Any]) -> dict[str, Any]:
        target_id = new_id("tgt")
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO targets(id, tenant_id, name, scope, exclude_list, guard_template,"
                " run_level, goal, model, notes, bulk, created_at, llm_profile_id, budget_usd,"
                " whitebox, source_dir, source_read_only, max_workers, test_window,"
                " spawn_mode, striker_turns, striker_minutes, noise, llm_fallbacks)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                    _workers(data),
                    json.dumps(data.get("test_window") or {}),
                    *_pool_values(data),
                ),
            )
        target = self.get_target(target_id)
        assert target is not None
        return target

    def update_target(self, target_id: str, data: dict[str, Any]) -> dict[str, Any] | None:
        with self.db.transaction():
            self.db.execute(
                "UPDATE targets SET name = ?, scope = ?, exclude_list = ?, guard_template = ?,"
                " run_level = ?, goal = ?, model = ?, notes = ?, bulk = ?, llm_profile_id = ?,"
                " budget_usd = ?, whitebox = ?, source_dir = ?, source_read_only = ?,"
                " max_workers = ?, test_window = ?, spawn_mode = ?, striker_turns = ?,"
                " striker_minutes = ?, noise = ?, llm_fallbacks = ? WHERE id = ?",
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
                    _workers(data),
                    json.dumps(data.get("test_window") or {}),
                    *_pool_values(data),
                    target_id,
                ),
            )
        return self.get_target(target_id)

    def get_target_auth(self, target_id: str) -> dict[str, Any]:
        """The target's full authentication settings, secrets included."""
        row = self._one("SELECT auth FROM targets WHERE id = ?", (target_id,))
        return self._open_auth(target_id, row["auth"] if row else None)

    def set_target_auth(self, target_id: str, auth: dict[str, Any]) -> None:
        sealed = self.box.seal(json.dumps(auth), f"targets.auth:{target_id}")
        with self.db.transaction():
            self.db.execute("UPDATE targets SET auth = ? WHERE id = ?", (sealed, target_id))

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
        with self.db.transaction():
            rowcount = self.db.execute("DELETE FROM targets WHERE id = ?", (target_id,))
        return rowcount > 0

    # -- runs -----------------------------------------------------------------

    def delete_run(self, run_id: str) -> bool:
        """Delete a run and its Grid (tasks, Relays, facts, findings, logs, events)."""
        with self.db.transaction():
            if "bb_artifacts_fts" in self.db.tables():
                self.db.execute("DELETE FROM bb_artifacts_fts WHERE run_id = ?", (run_id,))
            rowcount = self.db.execute("DELETE FROM runs WHERE id = ?", (run_id,))
        return rowcount > 0

    @staticmethod
    def _run(row: dict[str, Any]) -> dict[str, Any]:
        data = dict(row)
        data["findings"] = loads_clean(data["findings"] or "[]")
        data["mode"] = data.get("mode") or "strix"
        return data

    def create_run(
        self,
        target_id: str,
        *,
        max_turns: int,
        model: str,
        llm_profile: str | None = None,
        budget_usd: float = 0,
        mode: str = "strix",
        parent_run_id: str = "",
        verify_finding_id: str = "",
        source_scope: str = "full",
        baseline_run_id: str = "",
    ) -> dict[str, Any]:
        run_id = new_id("run")
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO runs(id, target_id, status, max_turns, model, created_at, llm_profile,"
                " budget_usd, mode, parent_run_id, verify_finding_id, source_scope,"
                " baseline_run_id)"
                " VALUES(?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    run_id,
                    target_id,
                    max_turns,
                    model,
                    now(),
                    llm_profile,
                    budget_usd,
                    mode,
                    parent_run_id,
                    verify_finding_id,
                    source_scope,
                    baseline_run_id,
                ),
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
        with self.db.transaction():
            self.db.execute(f"UPDATE runs SET {cols} WHERE id = ?", (*fields.values(), run_id))  # noqa: S608  # nosec B608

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

    # -- finding evidence (v0.9.0e) -------------------------------------------

    def add_evidence(self, row: dict[str, Any]) -> bool:
        """Insert one evidence link; False when the same link is already stored."""
        fields = {"id": new_id("ev"), "created_at": now(), **row}
        cols = ", ".join(fields)
        marks = ", ".join("?" for _ in fields)
        with self.db.transaction():
            sql = f"INSERT INTO finding_evidence({cols}) VALUES({marks}) ON CONFLICT(dedup) DO NOTHING"  # noqa: E501  # nosec B608
            added = self.db.execute(sql, tuple(fields.values()))
        return added > 0

    def evidence_for(self, target_id: str, fkey: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM finding_evidence WHERE target_id = ? AND fkey = ?"
            " AND removed_at IS NULL ORDER BY created_at, id",
            (target_id, fkey),
        )

    def evidence_of_targets(self, target_ids: list[str]) -> list[dict[str, Any]]:
        """Live, resolved evidence rows of these targets (no blobs)."""
        if not target_ids:
            return []
        marks = ", ".join("?" for _ in target_ids)
        cols = "target_id, fkey, role, created_at"
        live = "removed_at IS NULL AND fkey <> ''"
        sql = f"SELECT {cols} FROM finding_evidence WHERE {live} AND target_id IN ({marks})"  # noqa: S608  # nosec B608
        return self._all(sql, tuple(target_ids))

    def evidence_unresolved(self, owner_run_id: str) -> list[dict[str, Any]]:
        return self._all(
            "SELECT * FROM finding_evidence WHERE owner_run_id = ? AND fkey = ''",
            (owner_run_id,),
        )

    def get_evidence(self, evidence_id: str) -> dict[str, Any] | None:
        return self._one("SELECT * FROM finding_evidence WHERE id = ?", (evidence_id,))

    def resolve_evidence(self, evidence_id: str, run_finding: str, fkey: str) -> None:
        with self.db.transaction():
            self.db.execute(
                "UPDATE finding_evidence SET run_finding = ?, fkey = ? WHERE id = ?",
                (run_finding, fkey, evidence_id),
            )

    def remove_evidence(self, evidence_id: str) -> None:
        with self.db.transaction():
            self.db.execute(
                "UPDATE finding_evidence SET removed_at = ? WHERE id = ? AND removed_at IS NULL",
                (now(), evidence_id),
            )

    # -- finding status (STEP 8) ----------------------------------------------

    def finding_states(self, target_ids: list[str]) -> dict[tuple[str, str], dict[str, Any]]:
        """Operator status of findings, keyed by (target id, finding key)."""
        if not target_ids:
            return {}
        marks = ", ".join("?" for _ in target_ids)
        rows = self._all(
            f"SELECT * FROM finding_states WHERE target_id IN ({marks})",  # noqa: S608  # nosec B608
            tuple(target_ids),
        )
        return {(r["target_id"], r["fkey"]): r for r in rows}

    def set_finding_state(
        self, target_id: str, fkey: str, status: str, note: str
    ) -> dict[str, Any]:
        stamp = now()
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO finding_states(target_id, fkey, status, note, updated_at)"
                " VALUES(?, ?, ?, ?, ?) ON CONFLICT(target_id, fkey) DO UPDATE SET"
                " status = excluded.status, note = excluded.note,"
                " updated_at = excluded.updated_at",
                (target_id, fkey, status, note, stamp),
            )
        return {
            "target_id": target_id,
            "fkey": fkey,
            "status": status,
            "note": note,
            "updated_at": stamp,
        }


def open_store(data_dir: Path, database_url: str | None = None) -> Store:
    """The app's store: PostgreSQL when a URL is given, else ``<data>/senko.db``.

    The first time PostgreSQL is used and it is still empty, the rows of an existing
    ``senko.db`` are copied in, and the file is renamed ``senko.db.migrated`` so it
    is kept as a backup but never copied twice.
    """
    sqlite_path = data_dir / "senko.db"
    if not database_url:
        return Store(sqlite_path)
    store = Store(sqlite_path, database_url)
    if sqlite_path.is_file() and store.is_empty():
        logger.info("copying %s into %s", sqlite_path, safe_url(database_url))
        old = Store(sqlite_path)
        try:
            counts = store.copy_from(old)
        finally:
            old.close()
        backup = sqlite_path.with_name("senko.db.migrated")
        if backup.exists():
            backup = sqlite_path.with_name(f"senko.db.migrated-{uuid.uuid4().hex[:6]}")
        sqlite_path.rename(backup)
        logger.info("migrated to PostgreSQL: %s (old file kept as %s)", counts, backup.name)
    return store
