"""Thunderline: the two-way operator channel of a running scan, API side.

Operator -> agents: JSON files in ``<run_dir>/.state/inbox/`` (``kind`` steer,
chat or answer), processed by ``strix.core.operator_inbox`` about every 0.4 s.
Agents -> operator: ``.state/outbox/`` (replies from ``reply_to_operator``) and
``.state/requests/`` (open ``request_operator_input`` calls). Answers to input
requests are never stored by the API or echoed back to the browser.
"""

from __future__ import annotations

import json
import secrets
import time
from contextlib import suppress
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from strix.core.operator_inbox import (
    CHAT_PREFIX,
    DONE_DIR_NAME,
    inbox_dir,
    outbox_dir,
    requests_dir,
    write_json_atomic,
)


if TYPE_CHECKING:
    from pathlib import Path


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _load(path: Path) -> dict[str, Any] | None:
    try:
        item = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return item if isinstance(item, dict) else None


def _parse_time(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def read_requests(run_dir: Path) -> list[dict[str, Any]]:
    """Operator-input requests of a run, newest first. Expired ones say so."""
    now = datetime.now(UTC)
    items = []
    for path in requests_dir(run_dir).glob("rq_*.json"):
        item = _load(path)
        if item is None:
            continue
        item.pop("value", None)
        expires = _parse_time(item.get("expires_at"))
        if item.get("status") == "pending" and expires is not None:
            left = (expires - now).total_seconds()
            if left <= 0:
                item["status"] = "expired"
            item["seconds_left"] = max(0, int(left))
        items.append(item)
    items.sort(key=lambda i: str(i.get("created_at") or ""), reverse=True)
    return items


def pending_requests(run_dir: Path) -> list[dict[str, Any]]:
    return [r for r in read_requests(run_dir) if r.get("status") == "pending"]


def read_chat(run_dir: Path) -> list[dict[str, Any]]:
    """Operator messages, agent replies and input requests, oldest first."""
    entries: list[dict[str, Any]] = []
    folder = inbox_dir(run_dir)
    sent: list[tuple[Path, str | None]] = [(p, "queued") for p in folder.glob("*.json")]
    sent += [(p, None) for p in (folder / DONE_DIR_NAME).glob("*.json")]
    for path, queued in sent:
        item = _load(path)
        if item is None or item.get("kind") == "answer":
            continue
        entries.append(
            {
                "id": item.get("id") or path.stem,
                "role": "operator",
                "kind": item.get("kind") or "steer",
                "agent_id": item.get("agent_id"),
                "message": item.get("message") or "",
                "status": queued or item.get("status"),
                "error": None if queued else item.get("error"),
                "created_at": item.get("created_at") or item.get("processed_at"),
            }
        )
    for path in outbox_dir(run_dir).glob("*.json"):
        item = _load(path)
        if item is None:
            continue
        entries.append(
            {
                "id": item.get("id") or path.stem,
                "role": "agent",
                "kind": "reply",
                "agent_id": item.get("agent_id"),
                "agent_name": item.get("agent_name"),
                "reply_to": item.get("reply_to"),
                "message": item.get("message") or "",
                "created_at": item.get("created_at"),
            }
        )
    entries.extend(
        {
            "id": item["id"],
            "role": "agent",
            "kind": "request",
            "agent_id": item.get("agent_id"),
            "agent_name": item.get("agent_name"),
            "message": item.get("question") or "",
            "request": item,
            "created_at": item.get("created_at"),
        }
        for item in read_requests(run_dir)
    )

    def when(entry: dict[str, Any]) -> float:
        stamp = _parse_time(entry.get("created_at"))
        return stamp.timestamp() if stamp else 0.0

    entries.sort(key=when)
    return entries


def queue_item(
    run_dir: Path, item: dict[str, Any], *, prefix: str, wait_seconds: float
) -> dict[str, Any]:
    """Drop an item in the inbox; wait briefly for the engine to take it."""
    item_id = f"{prefix}_{secrets.token_hex(6)}"
    record = {"id": item_id, "created_at": _now(), **item}
    folder = inbox_dir(run_dir)
    write_json_atomic(folder / f"{item_id}.json", record)
    done = folder / DONE_DIR_NAME / f"{item_id}.json"
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        if done.is_file():
            with suppress(OSError, ValueError):
                result = dict(json.loads(done.read_text(encoding="utf-8")))
                result.pop("value", None)
                return result
        time.sleep(0.1)
    record.pop("value", None)
    return {**record, "status": "queued", "error": None}


__all__ = ["CHAT_PREFIX", "pending_requests", "queue_item", "read_chat", "read_requests"]
