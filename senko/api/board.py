"""The Blackboard of a run in blackboard mode (STEP 7A).

The board is the only thing workers, the planner and the operator share:

- **tasks**: one unit of work for one worker. ``pending`` until its prerequisites
  are met, then ``in_progress`` while a worker runs it, then ``done`` / ``partial``
  (ran out of turns, more to do) / ``blocked`` (needs a decision or a human:
  2FA, WAF, approval) / ``cancelled``.
- **handoffs**: every task that ran ends with exactly one handoff, written by the
  worker (``finish_task``) or, when the worker could not (crash, stop, turn limit),
  by the API from what the worker left behind (``source = "auto"``).
- **facts**: what is known about the target (endpoints, parameters, tech stack,
  accounts), deduplicated by kind + key. The planner plans from facts.
- **findings**: vulnerabilities, deduplicated by endpoint + parameter + class.
  ``suspected`` (a lead), ``reported`` (filed with Strix's report tool and its
  Safe PoC); 7C's verifier adds ``verified`` / ``false_positive``.
- **artifacts**: raw worker logs kept as files on disk, indexed for full-text
  search (PostgreSQL ``tsvector`` / SQLite FTS5) so workers can search each
  other's logs by keyword without loading them into their context.
"""

from __future__ import annotations

import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from senko.api.db import new_id
from strix.core.safe_url import split_url


if TYPE_CHECKING:
    from senko.api.db import Store


TASK_STATUSES = ("pending", "in_progress", "done", "partial", "blocked", "cancelled")
OPEN_TASK = ("pending", "in_progress")
HANDOFF_STATUSES = ("done", "partial", "blocked")
FINDING_STATUSES = ("suspected", "reported", "verified", "false_positive")
VERDICTS = ("verified", "unverified", "false_positive")  # a Sentinel's answer
ROLES = ("recon", "mapping", "vuln", "exploit", "verify", "general")
FACT_KINDS = (
    "endpoint",
    "parameter",
    "tech",
    "host",
    "service",
    "account",
    "credential",
    "auth",
    "file",
    "note",
)
SEVERITIES = ("critical", "high", "medium", "low", "info")
_SEVERITY_RANK = {s: i for i, s in enumerate(reversed(SEVERITIES))}

MAX_TEXT = 4000
MAX_LIST = 30
MAX_INDEXED_CHARS = 400_000  # PostgreSQL tsvector limit is 1 MB; keep well below


def now() -> str:
    """Microsecond timestamps: board rows written in the same second keep their order."""
    return datetime.now(UTC).isoformat(timespec="microseconds")


def _clip(value: Any, limit: int = MAX_TEXT) -> str:
    text = str(value or "").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _strings(value: Any, limit: int = MAX_LIST) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        return []
    return [_clip(v, 1000) for v in value if str(v or "").strip()][:limit]


def _loads(value: Any, default: Any) -> Any:
    if not isinstance(value, str):
        return default
    try:
        return json.loads(value)
    except ValueError:
        return default


def norm_severity(value: Any) -> str:
    text = str(value or "").lower().strip()
    return text if text in SEVERITIES else "info"


# -- dedup keys ---------------------------------------------------------------

_ID_SEGMENT = re.compile(r"^(\d+|[0-9a-f]{8,}|[0-9a-f-]{32,36})$", re.IGNORECASE)
_CWE = re.compile(r"cwe[-_ ]?(\d+)", re.IGNORECASE)
_CLASS_WORDS = {
    "sqli": ("sql injection", "sqli"),
    "xss": ("cross-site scripting", "cross site scripting", "xss"),
    "ssrf": ("server-side request forgery", "ssrf"),
    "idor": ("idor", "insecure direct object", "broken object level", "bola"),
    "csrf": ("csrf", "cross-site request forgery"),
    "rce": ("remote code execution", "command injection", "rce", "os command"),
    "lfi": ("path traversal", "directory traversal", "local file inclusion", "lfi"),
    "xxe": ("xxe", "xml external entit"),
    "ssti": ("template injection", "ssti"),
    "open_redirect": ("open redirect",),
    "auth_bypass": ("authentication bypass", "auth bypass", "login bypass"),
    "info_disclosure": ("information disclosure", "information exposure", "sensitive data"),
}


def norm_endpoint(value: Any) -> str:
    """``https://Host/a/123/b?x=1`` -> ``host/a/{id}/b``: one key for one route."""
    text = str(value or "").strip()
    if not text:
        return ""
    parts = split_url(text if "://" in text else f"//{text}" if "." in text.split("/")[0] else text)
    host = (parts.hostname or "").lower()
    path = parts.path or ""
    segments = ["{id}" if _ID_SEGMENT.match(s) else s.lower() for s in path.split("/") if s]
    return f"{host}/{'/'.join(segments)}".strip("/")


def vuln_class(title: Any = "", cwe: Any = None, given: Any = None) -> str:
    """A short class for dedup: explicit value, else CWE, else keywords of the title."""
    explicit = str(given or "").strip().lower()
    if explicit:
        return re.sub(r"[^a-z0-9]+", "_", explicit).strip("_")[:40] or "other"
    match = _CWE.search(str(cwe or ""))
    if match:
        return f"cwe-{match.group(1)}"
    lower = str(title or "").lower()
    for name, words in _CLASS_WORDS.items():
        if any(w in lower for w in words):
            return name
    return re.sub(r"[^a-z0-9]+", "_", lower).strip("_")[:40] or "other"


def finding_key(endpoint: Any, parameter: Any, klass: str) -> str:
    param = str(parameter or "").strip().lower()
    return f"{norm_endpoint(endpoint)}|{param}|{klass}"


_METHOD = re.compile(r"^(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\s+", re.IGNORECASE)


def fact_key(kind: str, value: str) -> str:
    text = value.strip()
    if kind == "endpoint":
        method = _METHOD.match(text)
        rest = text[method.end() :] if method else text
        route = norm_endpoint(rest) or rest.lower()
        return f"{method.group(1).upper()} {route}" if method else route
    return re.sub(r"\s+", " ", text.lower())[:300]


class Board:
    """Reads and writes one store's blackboard tables."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.db = store.db

    # -- tasks ------------------------------------------------------------------

    @staticmethod
    def _task(row: dict[str, Any]) -> dict[str, Any]:
        data = dict(row)
        data["prerequisites"] = _loads(data.get("prerequisites"), [])
        data["skills"] = _loads(data.get("skills"), [])
        data["mutating"] = bool(data.get("mutating"))
        data.pop("token", None)
        return data

    def add_task(
        self,
        run_id: str,
        *,
        title: str,
        objective: str,
        role: str = "general",
        prerequisites: list[str] | None = None,
        priority: int = 50,
        turn_budget: int = 60,
        created_by: str = "operator",
        parent_id: str | None = None,
        from_handoff_id: str | None = None,
    ) -> dict[str, Any]:
        task_id = new_id("tsk")
        role = role if role in ROLES else "general"
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO bb_tasks(id, run_id, parent_id, from_handoff_id, role, title,"
                " objective, prerequisites, status, priority, turn_budget, created_by, created_at)"
                " VALUES(?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)",
                (
                    task_id,
                    run_id,
                    parent_id,
                    from_handoff_id,
                    role,
                    _clip(title, 200),
                    _clip(objective),
                    json.dumps(list(prerequisites or [])),
                    int(priority),
                    max(1, int(turn_budget)),
                    created_by,
                    now(),
                ),
            )
        task = self.get_task(task_id)
        assert task is not None
        return task

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        row = self.db.one("SELECT * FROM bb_tasks WHERE id = ?", (task_id,))
        return self._task(row) if row else None

    def tasks(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.db.all(
            "SELECT * FROM bb_tasks WHERE run_id = ? ORDER BY created_at, id", (run_id,)
        )
        return [self._task(r) for r in rows]

    def update_task(self, task_id: str, **fields: Any) -> None:
        if not fields:
            return
        if "prerequisites" in fields:
            fields["prerequisites"] = json.dumps(fields["prerequisites"])
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(
            f"UPDATE bb_tasks SET {cols} WHERE id = ?",  # nosec B608
            (*fields.values(), task_id),
        )

    def claim(self, task_id: str) -> str | None:
        """Move a pending task to in_progress; returns the worker's token (None if taken)."""
        token = secrets.token_urlsafe(24)
        changed = self.db.execute(
            "UPDATE bb_tasks SET status = 'in_progress', token = ?, started_at = ?"
            " WHERE id = ? AND status IN ('pending', 'main')",
            (token, now(), task_id),
        )
        return token if changed else None

    def task_for_token(self, task_id: str, token: str) -> dict[str, Any] | None:
        row = self.db.one("SELECT * FROM bb_tasks WHERE id = ?", (task_id,))
        if row is None or not row.get("token") or not token:
            return None
        if not secrets.compare_digest(str(row["token"]), token):
            return None
        return self._task(row)

    def ready_tasks(self, run_id: str) -> list[dict[str, Any]]:
        """Pending tasks whose prerequisites all ended done/partial, best first."""
        tasks = self.tasks(run_id)
        status = {t["id"]: t["status"] for t in tasks}
        ready = [
            t
            for t in tasks
            if t["status"] == "pending"
            and all(status.get(p) in ("done", "partial") for p in t["prerequisites"])
        ]
        return sorted(ready, key=lambda t: (-int(t["priority"]), t["created_at"]))

    def dead_tasks(self, run_id: str) -> list[dict[str, Any]]:
        """Pending tasks that can never start: a prerequisite was blocked or cancelled."""
        tasks = self.tasks(run_id)
        status = {t["id"]: t["status"] for t in tasks}
        return [
            t
            for t in tasks
            if t["status"] == "pending"
            and any(
                status.get(p, "cancelled") in ("blocked", "cancelled") for p in t["prerequisites"]
            )
        ]

    # -- handoffs -----------------------------------------------------------------

    @staticmethod
    def _handoff(row: dict[str, Any]) -> dict[str, Any]:
        data = dict(row)
        for key in ("tried", "next_steps", "facts", "findings", "artifact_ids"):
            data[key] = _loads(data.get(key), [])
        return data

    def write_handoff(
        self,
        task: dict[str, Any],
        *,
        status: str,
        summary: str,
        tried: Any = None,
        next_steps: Any = None,
        blocker: str | None = None,
        source: str = "worker",
    ) -> dict[str, Any]:
        """The task's handoff. A worker's own handoff wins; an auto one never replaces it."""
        existing = self.handoff_for(task["id"])
        if existing is not None and (source == "auto" or existing["source"] == "worker"):
            return existing
        status = status if status in HANDOFF_STATUSES else "partial"
        facts = [
            r["id"] for r in self.db.all("SELECT id FROM bb_facts WHERE task_id = ?", (task["id"],))
        ]
        findings = [
            r["id"]
            for r in self.db.all("SELECT id FROM bb_findings WHERE task_id = ?", (task["id"],))
        ]
        values = (
            status,
            _clip(summary) or "(no summary)",
            json.dumps(_strings(tried)),
            json.dumps(_strings(next_steps)),
            _clip(blocker, 1000) or None,
            json.dumps(facts),
            json.dumps(findings),
            source,
        )
        with self.db.transaction():
            if existing is None:
                handoff_id = new_id("hof")
                self.db.execute(
                    "INSERT INTO bb_handoffs(id, run_id, task_id, status, summary, tried,"
                    " next_steps, blocker, facts, findings, source, created_at)"
                    " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (handoff_id, task["run_id"], task["id"], *values, now()),
                )
            else:
                handoff_id = existing["id"]
                self.db.execute(
                    "UPDATE bb_handoffs SET status = ?, summary = ?, tried = ?, next_steps = ?,"
                    " blocker = ?, facts = ?, findings = ?, source = ? WHERE id = ?",
                    (*values, handoff_id),
                )
        handoff = self.handoff_for(task["id"])
        assert handoff is not None
        return handoff

    def refresh_handoff_links(self, task_id: str, artifact_ids: list[str]) -> None:
        """After the worker ended: attach its artifacts and every fact/finding it left."""
        handoff = self.handoff_for(task_id)
        if handoff is None:
            return
        facts = [
            r["id"] for r in self.db.all("SELECT id FROM bb_facts WHERE task_id = ?", (task_id,))
        ]
        findings = [
            r["id"] for r in self.db.all("SELECT id FROM bb_findings WHERE task_id = ?", (task_id,))
        ]
        self.db.execute(
            "UPDATE bb_handoffs SET facts = ?, findings = ?, artifact_ids = ? WHERE id = ?",
            (json.dumps(facts), json.dumps(findings), json.dumps(artifact_ids), handoff["id"]),
        )

    def handoff_for(self, task_id: str) -> dict[str, Any] | None:
        row = self.db.one("SELECT * FROM bb_handoffs WHERE task_id = ?", (task_id,))
        return self._handoff(row) if row else None

    def get_handoff(self, handoff_id: str) -> dict[str, Any] | None:
        row = self.db.one("SELECT * FROM bb_handoffs WHERE id = ?", (handoff_id,))
        return self._handoff(row) if row else None

    def handoffs(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.db.all(
            "SELECT * FROM bb_handoffs WHERE run_id = ? ORDER BY created_at, id", (run_id,)
        )
        return [self._handoff(r) for r in rows]

    # -- facts ----------------------------------------------------------------------

    def add_fact(
        self,
        run_id: str,
        task_id: str | None,
        *,
        kind: str,
        value: str,
        detail: str | None = None,
    ) -> dict[str, Any]:
        """Record a fact; a fact already on the board only gets its ``seen`` count bumped."""
        kind = kind if kind in FACT_KINDS else "note"
        value = _clip(value, 1000)
        key = fact_key(kind, value)
        existing = self.db.one(
            "SELECT * FROM bb_facts WHERE run_id = ? AND kind = ? AND key = ?",
            (run_id, kind, key),
        )
        if existing is not None:
            self.db.execute("UPDATE bb_facts SET seen = seen + 1 WHERE id = ?", (existing["id"],))
            return {**existing, "seen": int(existing["seen"]) + 1, "duplicate": True}
        fact_id = new_id("fct")
        self.db.execute(
            "INSERT INTO bb_facts(id, run_id, task_id, kind, key, value, detail, created_at)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            (fact_id, run_id, task_id, kind, key, value, _clip(detail, 2000) or None, now()),
        )
        row = self.db.one("SELECT * FROM bb_facts WHERE id = ?", (fact_id,))
        assert row is not None
        return {**row, "duplicate": False}

    def facts(self, run_id: str) -> list[dict[str, Any]]:
        return self.db.all(
            "SELECT * FROM bb_facts WHERE run_id = ? ORDER BY kind, created_at", (run_id,)
        )

    # -- findings ---------------------------------------------------------------------

    def add_finding(
        self,
        run_id: str,
        task_id: str | None,
        *,
        title: str,
        endpoint: str | None = None,
        parameter: str | None = None,
        method: str | None = None,
        severity: str = "info",
        klass: str | None = None,
        cwe: str | None = None,
        status: str = "suspected",
        summary: str | None = None,
        report_ref: str | None = None,
    ) -> dict[str, Any]:
        """Record a finding, merged with the one of the same endpoint + parameter + class.

        A merge keeps the highest severity and the strongest status (a lead that
        is then filed with a Safe PoC becomes ``reported``).
        """
        klass = vuln_class(title, cwe, klass)
        key = finding_key(endpoint, parameter, klass)
        severity = norm_severity(severity)
        status = status if status in FINDING_STATUSES else "suspected"
        existing = self.db.one(
            "SELECT * FROM bb_findings WHERE run_id = ? AND dedup_key = ?", (run_id, key)
        )
        if existing is not None:
            order = FINDING_STATUSES.index
            fields: dict[str, Any] = {"seen": int(existing["seen"]) + 1, "updated_at": now()}
            if order(status) > order(existing["status"]) and existing["status"] != "false_positive":
                fields.update(status=status, title=_clip(title, 300))
                if summary:
                    fields["summary"] = _clip(summary)
            refs = str(existing.get("report_ref") or "").split()
            if report_ref and report_ref not in refs:
                fields["report_ref"] = " ".join([*refs, report_ref])
            if _SEVERITY_RANK[severity] > _SEVERITY_RANK.get(existing["severity"], 0):
                fields["severity"] = severity
            cols = ", ".join(f"{k} = ?" for k in fields)
            self.db.execute(
                f"UPDATE bb_findings SET {cols} WHERE id = ?",  # nosec B608
                (*fields.values(), existing["id"]),
            )
            row = self.db.one("SELECT * FROM bb_findings WHERE id = ?", (existing["id"],))
            assert row is not None
            return {**row, "duplicate": True}
        finding_id = new_id("fnd")
        stamp = now()
        self.db.execute(
            "INSERT INTO bb_findings(id, run_id, task_id, dedup_key, title, vuln_class, endpoint,"
            " parameter, method, severity, status, summary, report_ref, created_at, updated_at)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                finding_id,
                run_id,
                task_id,
                key,
                _clip(title, 300),
                klass,
                _clip(endpoint, 1000) or None,
                _clip(parameter, 200) or None,
                (str(method or "").upper()[:10] or None),
                severity,
                status,
                _clip(summary) or None,
                report_ref,
                stamp,
                stamp,
            ),
        )
        row = self.db.one("SELECT * FROM bb_findings WHERE id = ?", (finding_id,))
        assert row is not None
        return {**row, "duplicate": False}

    def verify_finding(self, run_id: str, report_id: str, verdict: str) -> dict[str, Any] | None:
        """A Verifier's verdict on a filed finding (by its engine report id)."""
        report_id = report_id.strip()
        for finding in self.findings(run_id):
            refs = str(finding.get("report_ref") or "").split()
            if not report_id or not any(r.rpartition(":")[2] == report_id for r in refs):
                continue
            mapped = verdict if verdict in ("verified", "false_positive") else "unverified"
            return self.set_verdict(finding["id"], mapped) or finding
        return None

    def get_finding(self, finding_id: str) -> dict[str, Any] | None:
        return self.db.one("SELECT * FROM bb_findings WHERE id = ?", (finding_id,))

    def set_verdict(
        self, finding_id: str, verdict: str, *, note: str = "", verify_run_id: str = ""
    ) -> dict[str, Any] | None:
        """A Sentinel's verdict on one Grid finding (on-demand verification, v0.9.0a).

        ``verified`` and ``false_positive`` also become the finding's status;
        ``unverified`` (could not reproduce, blocked) keeps the status as it was.
        """
        finding = self.get_finding(finding_id)
        if finding is None:
            return None
        verdict = verdict if verdict in VERDICTS else "unverified"
        fields: dict[str, Any] = {
            "verdict": verdict,
            "verdict_note": _clip(note, 8000),
            "verified_at": now(),
            "updated_at": now(),
        }
        if verify_run_id:
            fields["verify_run_id"] = verify_run_id
        if verdict in ("verified", "false_positive"):
            fields["status"] = verdict
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.db.execute(
            f"UPDATE bb_findings SET {cols} WHERE id = ?",  # nosec B608
            (*fields.values(), finding_id),
        )
        return self.get_finding(finding_id)

    def mark_verifying(self, finding_id: str, verify_run_id: str) -> None:
        """Link a finding to the verify run that checks it (the verdict comes later)."""
        self.db.execute(
            "UPDATE bb_findings SET verify_run_id = ?, verdict = '', updated_at = ? WHERE id = ?",
            (verify_run_id, now(), finding_id),
        )

    def findings(self, run_id: str) -> list[dict[str, Any]]:
        return self.db.all(
            "SELECT * FROM bb_findings WHERE run_id = ? ORDER BY created_at", (run_id,)
        )

    # -- artifacts ----------------------------------------------------------------------

    def add_artifact(
        self,
        run_id: str,
        task_id: str | None,
        *,
        kind: str,
        title: str,
        path: str,
        content: str,
        size: int,
    ) -> dict[str, Any]:
        art = {
            "id": new_id("art"),
            "run_id": run_id,
            "task_id": task_id,
            "kind": kind,
            "title": _clip(title, 300),
            "path": path,
            "size": int(size),
            "content": content[:MAX_INDEXED_CHARS].replace("\x00", ""),
            "created_at": now(),
        }
        with self.db.transaction():
            self.db.execute(
                "INSERT INTO bb_artifacts(id, run_id, task_id, kind, title, path, size, content,"
                " created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)",
                tuple(art.values()),
            )
            self.store.index_artifact(art)
            self.db.execute(
                "UPDATE bb_facts SET artifact_id = ? WHERE task_id = ? AND artifact_id IS NULL",
                (art["id"], task_id),
            )
            self.db.execute(
                "UPDATE bb_findings SET artifact_id = ? WHERE task_id = ? AND artifact_id IS NULL",
                (art["id"], task_id),
            )
        return {k: v for k, v in art.items() if k != "content"}

    def artifacts(self, run_id: str) -> list[dict[str, Any]]:
        return self.db.all(
            "SELECT id, run_id, task_id, kind, title, path, size, created_at FROM bb_artifacts"
            " WHERE run_id = ? ORDER BY created_at",
            (run_id,),
        )

    def get_artifact(self, artifact_id: str) -> dict[str, Any] | None:
        return self.db.one(
            "SELECT id, run_id, task_id, kind, title, path, size, created_at FROM bb_artifacts"
            " WHERE id = ?",
            (artifact_id,),
        )

    def search(self, run_ids: list[str], query: str, limit: int = 8) -> list[dict[str, Any]]:
        """Full-text search over the raw logs of ``run_ids``, with short snippets."""
        query = query.strip()[:200]
        if not query or not run_ids:
            return []
        marks = ", ".join("?" for _ in run_ids)
        limit = max(1, min(limit, 25))
        if self.db.postgres:
            plain = re.sub(r"[/._:=?&#@-]+", " ", query).strip() or query
            return self.db.all(
                "SELECT id, run_id, task_id, kind, title, created_at,"
                " ts_headline('simple', content, q, 'MaxFragments=3, MaxWords=25, MinWords=8,"
                " StartSel=«, StopSel=»') AS snippet"
                " FROM bb_artifacts, websearch_to_tsquery('simple', ?) AS q"
                f" WHERE run_id IN ({marks}) AND tsv @@ q"  # nosec B608
                " ORDER BY ts_rank(tsv, q) DESC LIMIT ?",
                (plain, *run_ids, limit),
            )
        if self.store.fts:
            words = [w for w in re.findall(r"[\w./:-]+", query) if w][:12]
            if words:
                match = " ".join('"' + w.replace('"', "") + '"' for w in words)
                return self.db.all(
                    "SELECT a.id, a.run_id, a.task_id, a.kind, a.title, a.created_at,"
                    " snippet(bb_artifacts_fts, 1, '«', '»', ' … ', 25) AS snippet"
                    " FROM bb_artifacts_fts"
                    " JOIN bb_artifacts a ON a.id = bb_artifacts_fts.artifact_id"
                    f" WHERE bb_artifacts_fts MATCH ? AND a.run_id IN ({marks})"  # nosec B608
                    " ORDER BY rank LIMIT ?",
                    (match, *run_ids, limit),
                )
        rows = self.db.all(
            "SELECT id, run_id, task_id, kind, title, created_at, content FROM bb_artifacts"
            f" WHERE run_id IN ({marks}) AND content LIKE ? LIMIT ?",  # nosec B608
            (*run_ids, f"%{query}%", limit),
        )
        for row in rows:
            content = str(row.pop("content"))
            at = content.lower().find(query.lower())
            row["snippet"] = content[max(0, at - 120) : at + 200]
        return rows

    def search_board(self, run_ids: list[str], query: str, limit: int = 10) -> dict[str, Any]:
        """Facts and findings whose text contains ``query``."""
        query = query.strip()[:200]
        if not query or not run_ids:
            return {"facts": [], "findings": []}
        marks = ", ".join("?" for _ in run_ids)
        like = f"%{query.lower()}%"
        facts = self.db.all(
            "SELECT id, run_id, task_id, kind, value, detail, artifact_id FROM bb_facts"
            f" WHERE run_id IN ({marks}) AND (lower(value) LIKE ?"  # nosec B608
            " OR lower(coalesce(detail, '')) LIKE ?) ORDER BY created_at DESC LIMIT ?",
            (*run_ids, like, like, limit),
        )
        findings = self.db.all(
            "SELECT id, run_id, task_id, title, endpoint, parameter, severity, status, artifact_id"
            f" FROM bb_findings WHERE run_id IN ({marks}) AND (lower(title) LIKE ?"  # nosec B608
            " OR lower(coalesce(endpoint, '')) LIKE ? OR lower(coalesce(summary, '')) LIKE ?)"
            " ORDER BY created_at DESC LIMIT ?",
            (*run_ids, like, like, like, limit),
        )
        return {"facts": facts, "findings": findings}

    def unplanned_handoffs(self, run_id: str) -> list[dict[str, Any]]:
        """Handoffs the planner has not read yet (oldest first)."""
        rows = self.db.all(
            "SELECT * FROM bb_handoffs WHERE run_id = ? AND planned = 0 ORDER BY created_at, id",
            (run_id,),
        )
        return [self._handoff(r) for r in rows]

    def mark_planned(self, handoff_ids: list[str]) -> None:
        for handoff_id in handoff_ids:
            self.db.execute("UPDATE bb_handoffs SET planned = 1 WHERE id = ?", (handoff_id,))

    # -- planner / main log ---------------------------------------------------------------

    def add_event(
        self,
        run_id: str,
        *,
        actor: str,
        kind: str,
        summary: str,
        detail: dict[str, Any] | None = None,
        cost_usd: float | None = None,
    ) -> dict[str, Any]:
        """One line of the run's log: what the planner, Main, the operator or Senko decided."""
        event = {
            "id": new_id("evt"),
            "run_id": run_id,
            "actor": actor,
            "kind": kind,
            "summary": _clip(summary, 2000),
            "detail": json.dumps(detail or {}, ensure_ascii=False, default=str),
            "cost_usd": cost_usd,
            "created_at": now(),
        }
        self.db.execute(
            "INSERT INTO bb_events(id, run_id, actor, kind, summary, detail, cost_usd, created_at)"
            " VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
            tuple(event.values()),
        )
        return {**event, "detail": detail or {}}

    def events(self, run_id: str, *, actor: str | None = None) -> list[dict[str, Any]]:
        if actor is None:
            rows = self.db.all(
                "SELECT * FROM bb_events WHERE run_id = ? ORDER BY created_at, id", (run_id,)
            )
        else:
            rows = self.db.all(
                "SELECT * FROM bb_events WHERE run_id = ? AND actor = ? ORDER BY created_at, id",
                (run_id, actor),
            )
        return [{**r, "detail": _loads(r.get("detail"), {})} for r in rows]

    def brain_cost(self, run_id: str) -> float:
        row = self.db.one(
            "SELECT coalesce(sum(cost_usd), 0) AS total FROM bb_events WHERE run_id = ?", (run_id,)
        )
        return float(row["total"]) if row else 0.0

    # -- decisions (questions to the operator) ----------------------------------------------

    @staticmethod
    def _decision(row: dict[str, Any]) -> dict[str, Any]:
        data = dict(row)
        data["options"] = _loads(data.get("options"), [])
        data["detail"] = _loads(data.get("detail"), {})
        data["handled"] = bool(data.get("handled"))
        return data

    # -- hypotheses (v0.9.0g) ------------------------------------------------------

    HYPOTHESIS_STATES = ("open", "confirmed", "refuted", "abandoned")

    @staticmethod
    def hypothesis_key(title: Any) -> str:
        words = re.sub(r"[^a-z0-9]+", " ", str(title or "").lower()).split()
        return " ".join(words)[:200]

    @staticmethod
    def _hypothesis(row: dict[str, Any]) -> dict[str, Any]:
        data = dict(row)
        data["task_ids"] = _loads(data.get("task_ids"), [])
        data["reopened"] = int(data.get("reopened") or 0)
        return data

    def hypotheses(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.db.all(
            "SELECT * FROM bb_hypotheses WHERE run_id = ? ORDER BY created_at, id", (run_id,)
        )
        return [self._hypothesis(r) for r in rows]

    def get_hypothesis(self, hypothesis_id: str) -> dict[str, Any] | None:
        row = self.db.one("SELECT * FROM bb_hypotheses WHERE id = ?", (hypothesis_id,))
        return self._hypothesis(row) if row else None

    def add_hypotheses(
        self, run_id: str, items: list[dict[str, Any]], *, created_by: str
    ) -> dict[str, Any]:
        """Record hypotheses; a title already on the ledger is not added twice."""
        known = {h["hkey"]: h for h in self.hypotheses(run_id)}
        added, skipped = [], []
        for item in items[:MAX_LIST]:
            title = _clip(item.get("title"), 300)
            key = self.hypothesis_key(title)
            if not key:
                continue
            twin = known.get(key)
            if twin is not None:
                skipped.append({"title": title, "id": twin["id"], "status": twin["status"]})
                continue
            row = {
                "id": new_id("hyp"),
                "run_id": run_id,
                "title": title,
                "hkey": key,
                "rationale": _clip(item.get("rationale"), 2000),
                "created_by": created_by,
                "created_at": now(),
            }
            with self.db.transaction():
                self.db.execute(
                    "INSERT INTO bb_hypotheses(id, run_id, title, hkey, rationale, created_by,"
                    " created_at) VALUES(?, ?, ?, ?, ?, ?, ?)",
                    tuple(row.values()),
                )
            known[key] = {**row, "status": "open"}
            added.append({"id": row["id"], "title": title})
        return {"added": added, "skipped": skipped}

    def close_hypothesis(self, hypothesis_id: str, status: str, reason: str) -> dict[str, Any]:
        if status not in ("confirmed", "refuted", "abandoned"):
            raise ValueError("status must be confirmed, refuted or abandoned")
        if not reason.strip():
            raise ValueError("closing a hypothesis needs a reason (what showed it)")
        with self.db.transaction():
            self.db.execute(
                "UPDATE bb_hypotheses SET status = ?, reason = ?, closed_at = ? WHERE id = ?",
                (status, _clip(reason, 2000), now(), hypothesis_id),
            )
        return self.get_hypothesis(hypothesis_id) or {}

    def reopen_hypothesis(self, hypothesis_id: str, evidence: str) -> None:
        with self.db.transaction():
            self.db.execute(
                "UPDATE bb_hypotheses SET status = 'open', closed_at = NULL,"
                " reason = ?, reopened = reopened + 1 WHERE id = ?",
                (_clip(f"reopened with new evidence: {evidence}", 2000), hypothesis_id),
            )

    def link_hypothesis(self, hypothesis_id: str, task_id: str) -> None:
        hyp = self.get_hypothesis(hypothesis_id)
        if hyp is None or task_id in hyp["task_ids"]:
            return
        with self.db.transaction():
            self.db.execute(
                "UPDATE bb_hypotheses SET task_ids = ? WHERE id = ?",
                (json.dumps([*hyp["task_ids"], task_id][-50:]), hypothesis_id),
            )

    def add_decision(
        self,
        run_id: str,
        *,
        kind: str,
        question: str,
        options: list[str],
        default_option: str,
        timeout_seconds: int,
        detail: dict[str, Any] | None = None,
        status: str = "pending",
    ) -> dict[str, Any]:
        """A question for the operator (``pending``) or for Main first (``main``)."""
        decision_id = new_id("dec")
        created = datetime.now(UTC)
        expires = created + timedelta(seconds=max(30, timeout_seconds))
        self.db.execute(
            "INSERT INTO bb_decisions(id, run_id, kind, question, options, default_option,"
            " status, detail, expires_at, created_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                decision_id,
                run_id,
                kind,
                _clip(question, 2000),
                json.dumps([_clip(o, 200) for o in options][:6]),
                _clip(default_option, 200),
                status,
                json.dumps(detail or {}, ensure_ascii=False, default=str),
                expires.isoformat(timespec="seconds"),
                created.isoformat(timespec="microseconds"),
            ),
        )
        decision = self.get_decision(decision_id)
        assert decision is not None
        return decision

    def get_decision(self, decision_id: str) -> dict[str, Any] | None:
        row = self.db.one("SELECT * FROM bb_decisions WHERE id = ?", (decision_id,))
        return self._decision(row) if row else None

    def decisions(self, run_id: str, *, status: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM bb_decisions WHERE run_id = ?"
        args: tuple[Any, ...] = (run_id,)
        if status is not None:
            sql += " AND status = ?"
            args = (run_id, status)
        return [self._decision(r) for r in self.db.all(sql + " ORDER BY created_at", args)]

    def answer_decision(self, decision_id: str, answer: str, *, by: str) -> bool:
        """Record an answer (``by`` operator / timeout / main); False if it was not pending."""
        changed = self.db.execute(
            "UPDATE bb_decisions SET status = ?, answer = ?, answered_by = ?, answered_at = ?"
            " WHERE id = ? AND status IN ('pending', 'main')",
            (
                "timeout" if by == "timeout" else "answered",
                _clip(answer, 2000),
                by,
                now(),
                decision_id,
            ),
        )
        return changed > 0

    def ask_operator(
        self,
        decision_id: str,
        *,
        default_option: str,
        timeout_seconds: int,
        detail: dict[str, Any] | None = None,
        question: str | None = None,
    ) -> None:
        """Hand a decision Main looked at to the operator (it becomes ``pending``)."""
        current = self.get_decision(decision_id)
        if current is None:
            return
        expires = datetime.now(UTC) + timedelta(seconds=max(30, timeout_seconds))
        self.db.execute(
            "UPDATE bb_decisions SET status = 'pending', default_option = ?, detail = ?,"
            " question = ?, expires_at = ? WHERE id = ?",
            (
                _clip(default_option, 200),
                json.dumps(
                    {**current["detail"], **(detail or {})}, ensure_ascii=False, default=str
                ),
                _clip(question or current["question"], 2000),
                expires.isoformat(timespec="seconds"),
                decision_id,
            ),
        )

    def expired_decisions(self, run_id: str) -> list[dict[str, Any]]:
        stamp = datetime.now(UTC).isoformat(timespec="seconds")
        rows = self.db.all(
            "SELECT * FROM bb_decisions WHERE run_id = ? AND status = 'pending' AND expires_at < ?",
            (run_id, stamp),
        )
        return [self._decision(r) for r in rows]

    def unhandled_decisions(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.db.all(
            "SELECT * FROM bb_decisions WHERE run_id = ? AND status <> 'pending' AND handled = 0"
            " ORDER BY created_at",
            (run_id,),
        )
        return [self._decision(r) for r in rows]

    def mark_handled(self, decision_id: str) -> None:
        self.db.execute("UPDATE bb_decisions SET handled = 1 WHERE id = ?", (decision_id,))

    # -- whole board ------------------------------------------------------------------------

    def snapshot(self, run_id: str) -> dict[str, Any]:
        tasks = self.tasks(run_id)
        counts = dict.fromkeys(TASK_STATUSES, 0)
        for task in tasks:
            counts[task["status"]] = counts.get(task["status"], 0) + 1
        return {
            "run_id": run_id,
            "counts": counts,
            "turns_used": sum(int(t["turns_used"] or 0) for t in tasks),
            "tasks": tasks,
            "handoffs": self.handoffs(run_id),
            "facts": self.facts(run_id),
            "findings": self.findings(run_id),
            "artifacts": self.artifacts(run_id),
            "events": self.events(run_id),
            "decisions": self.decisions(run_id),
        }

    def brief(self, run_id: str, *, max_facts: int = 80, max_findings: int = 40) -> str:
        """The board as short text: what a new worker is told is already known."""
        lines: list[str] = []
        facts = self.facts(run_id)
        if facts:
            lines.append("Known facts:")
            lines.extend(f"- [{f['kind']}] {f['value']}" for f in facts[:max_facts])
            if len(facts) > max_facts:
                lines.append(f"- … {len(facts) - max_facts} more (search_blackboard)")
        findings = self.findings(run_id)
        if findings:
            lines.append("Findings already on the board (do not re-report):")
            for f in findings[:max_findings]:
                where = " ".join(x for x in (f["method"], f["endpoint"]) if x)
                param = f" param={f['parameter']}" if f["parameter"] else ""
                lines.append(
                    f"- [{f['severity']}/{f['status']}] {f['title']} {where}{param}".rstrip()
                )
        closed = [
            (t, self.handoff_for(t["id"]))
            for t in self.tasks(run_id)
            if t["status"] in ("done", "partial", "blocked", "cancelled")
        ]
        if closed:
            lines.append("Tasks already handled:")
            for task, handoff in closed[-20:]:
                outcome = f" — {_clip(handoff['summary'], 200)}" if handoff else ""
                lines.append(f"- ({task['status']}) {task['title']}{outcome}")
        return "\n".join(lines)


__all__ = [
    "FACT_KINDS",
    "FINDING_STATUSES",
    "HANDOFF_STATUSES",
    "ROLES",
    "TASK_STATUSES",
    "VERDICTS",
    "Board",
    "finding_key",
    "norm_endpoint",
    "vuln_class",
]
