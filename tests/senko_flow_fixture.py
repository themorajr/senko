"""A small multi-agent run directory, as a headless engine run leaves it."""

from __future__ import annotations

import json
import sqlite3
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from pathlib import Path

ROOT, RECON, SQLI, AUTH, IDOR = "a0root01", "a0recon1", "a0sqli01", "a0auth01", "a0idor01"


def _call(call_id: str, name: str, args: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "function_call",
        "call_id": call_id,
        "name": name,
        "arguments": json.dumps(args),
    }


def _out(call_id: str, output: Any) -> dict[str, Any]:
    return {"type": "function_call_output", "call_id": call_id, "output": json.dumps(output)}


def _say(text: str) -> dict[str, Any]:
    return {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": text}],
    }


def seed_run_dir(run_dir: Path, *, finished: bool = False) -> Path:
    state = run_dir / ".state"
    state.mkdir(parents=True, exist_ok=True)
    (run_dir / "run.json").write_text(
        json.dumps(
            {
                "status": "completed" if finished else "running",
                "start_time": "2026-12-10T10:00:00+00:00",
                "end_time": "2026-12-10T10:30:00+00:00" if finished else None,
                "targets_info": [{"original": "https://shop.example.com"}],
                "user_instruction": "Focus on the admin area and customer data.",
            }
        ),
        encoding="utf-8",
    )
    statuses = {
        ROOT: "running",
        RECON: "completed",
        SQLI: "completed",
        AUTH: "running",
        IDOR: "running",
    }
    (state / "agents.json").write_text(
        json.dumps(
            {
                "statuses": statuses,
                "names": {
                    ROOT: "Senko",
                    RECON: "Recon Specialist",
                    SQLI: "SQLi Specialist",
                    AUTH: "Auth Specialist",
                    IDOR: "IDOR Validator",
                },
                "parent_of": {ROOT: None, RECON: ROOT, SQLI: ROOT, AUTH: ROOT, IDOR: AUTH},
                "metadata": {
                    ROOT: {"task": "Get admin access and customer data on shop.example.com"},
                    RECON: {"task": "Map hosts, endpoints and tech", "skills": ["recon"]},
                    SQLI: {"task": "Test /search and /api/v2 for SQL injection"},
                    AUTH: {"task": "Test the admin login and session handling"},
                    IDOR: {"task": "Check /api/v2/orders/{id} for IDOR"},
                },
                "errors": {},
            }
        ),
        encoding="utf-8",
    )
    rows: list[tuple[str, dict[str, Any], str]] = [
        (ROOT, {"role": "user", "content": "task"}, "2026-12-10 10:00:01"),
        (ROOT, _say("Starting with recon."), "2026-12-10 10:00:05"),
        (ROOT, _call("c1", "create_agent", {"name": "Recon Specialist"}), "2026-12-10 10:00:10"),
        (ROOT, _out("c1", {"success": True, "agent_id": RECON}), "2026-12-10 10:00:11"),
        (RECON, {"role": "user", "content": "task"}, "2026-12-10 10:00:12"),
        (
            RECON,
            _call("r1", "terminal_execute", {"command": "httpx -l hosts"}),
            "2026-12-10 10:01:00",
        ),
        (RECON, _out("r1", {"ok": True}), "2026-12-10 10:02:00"),
        (
            RECON,
            _call(
                "r2",
                "agent_finish",
                {
                    "result_summary": "Mapped 14 endpoints; admin panel at /admin",
                    "findings": ["/admin login", "/api/v2 REST API"],
                    "open_items": ["Password reset flow not tested"],
                },
            ),
            "2026-12-10 10:05:00",
        ),
        (RECON, _out("r2", {"success": True}), "2026-12-10 10:05:01"),
        (ROOT, _call("c2", "create_agent", {"name": "SQLi Specialist"}), "2026-12-10 10:06:00"),
        (ROOT, _out("c2", {"success": True, "agent_id": SQLI}), "2026-12-10 10:06:01"),
        (ROOT, _call("c3", "create_agent", {"name": "Auth Specialist"}), "2026-12-10 10:06:30"),
        (ROOT, _out("c3", {"success": True, "agent_id": AUTH}), "2026-12-10 10:06:31"),
        (SQLI, {"role": "user", "content": "task"}, "2026-12-10 10:06:02"),
        (
            SQLI,
            _call("s1", "agent_finish", {"result_summary": "Error-based SQLi in /search?q"}),
            "2026-12-10 10:12:00",
        ),
        (SQLI, _out("s1", {"success": True}), "2026-12-10 10:12:01"),
        (AUTH, {"role": "user", "content": "task"}, "2026-12-10 10:06:32"),
        (AUTH, _call("a1", "create_agent", {"name": "IDOR Validator"}), "2026-12-10 10:08:00"),
        (AUTH, _out("a1", {"success": True, "agent_id": IDOR}), "2026-12-10 10:08:01"),
        (IDOR, {"role": "user", "content": "task"}, "2026-12-10 10:08:02"),
        (
            ROOT,
            _call(
                "c4", "send_message_to_agent", {"target_agent_id": AUTH, "message": "SQLi found"}
            ),
            "2026-12-10 10:12:30",
        ),
        (ROOT, _out("c4", {"success": True}), "2026-12-10 10:12:31"),
        (
            AUTH,
            {"role": "user", "content": "[Operator instruction]\nSkip brute force."},
            "2026-12-10 10:13:00",
        ),
        (
            AUTH,
            _say("Understood, no brute force. Checking session cookies."),
            "2026-12-10 10:13:05",
        ),
        (
            AUTH,
            _call("a2", "browser_action", {"action": "goto", "url": "/admin"}),
            "2026-12-10 10:14:00",
        ),
    ]
    db = sqlite3.connect(state / "agents.db")
    db.execute(
        "create table agent_messages (id integer primary key, session_id text, "
        "message_data text, created_at text)"
    )
    db.executemany(
        "insert into agent_messages (session_id, message_data, created_at) values (?, ?, ?)",
        [(aid, json.dumps(item), at) for aid, item, at in rows],
    )
    db.commit()
    db.close()
    vulns = [
        {
            "id": "vuln-0001",
            "title": "SQL injection in /search",
            "severity": "critical",
            "cvss": 9.8,
            "agent_id": SQLI,
            "agent_name": "SQLi Specialist",
            "endpoint": "/search",
            "timestamp": "2026-12-10T10:11:00+00:00",
        },
        {
            "id": "vuln-0002",
            "title": "IDOR on /api/v2/orders/{id}",
            "severity": "high",
            "cvss": 7.5,
            "agent_id": IDOR,
            "agent_name": "IDOR Validator",
            "timestamp": "2026-12-10T10:15:00+00:00",
        },
    ]
    (run_dir / "vulnerabilities.json").write_text(json.dumps(vulns), encoding="utf-8")
    done = state / "inbox" / "done"
    done.mkdir(parents=True, exist_ok=True)
    (done / "st_seed01.json").write_text(
        json.dumps(
            {
                "id": "st_seed01",
                "agent_id": AUTH,
                "message": "Skip brute force.",
                "created_at": "2026-12-09T10:12:59+00:00",
                "status": "delivered",
                "error": None,
            }
        ),
        encoding="utf-8",
    )
    return run_dir
