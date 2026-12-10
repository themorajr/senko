"""File inbox that lets an operator steer agents of a headless scan.

A headless scan runs in its own process (or container), so the Senko API
cannot reach the in-process coordinator. Instead it drops one JSON file per
instruction into ``<run_dir>/.state/inbox/``::

    {"id": "st_ab12cd34", "agent_id": "a1b2c3d4" | null, "message": "..."}

The engine polls that folder, hands each instruction to
:meth:`AgentCoordinator.steer` (``agent_id`` null means the root agent) and
moves the outcome to ``inbox/done/<id>.json`` with ``status`` ``delivered`` or
``rejected``. Files are written with a temp name and renamed, so a reader
never sees a half-written instruction.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from strix.core.paths import runtime_state_dir


if TYPE_CHECKING:
    from pathlib import Path

    from strix.core.agents import AgentCoordinator


logger = logging.getLogger(__name__)

INBOX_DIR_NAME = "inbox"
DONE_DIR_NAME = "done"
MAX_MESSAGE_CHARS = 8000
OPERATOR_PREFIX = "[Operator instruction]"
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def inbox_dir(run_dir: Path) -> Path:
    return runtime_state_dir(run_dir) / INBOX_DIR_NAME


def operator_message(text: str) -> str:
    """The session text an agent receives for an operator instruction."""
    return f"{OPERATOR_PREFIX}\n{text.strip()}"


def write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


async def process_inbox_once(coordinator: AgentCoordinator, run_dir: Path) -> int:
    """Deliver every queued instruction once; returns how many were handled."""
    folder = inbox_dir(run_dir)
    if not folder.is_dir():
        return 0
    handled = 0
    for path in sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime):
        try:
            item = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            logger.warning("operator inbox: unreadable instruction %s", path.name)
            item = {}
        item = item if isinstance(item, dict) else {}
        steer_id = str(item.get("id") or path.stem)
        if not _ID_RE.match(steer_id):
            steer_id = path.stem
        message = str(item.get("message") or "").strip()[:MAX_MESSAGE_CHARS]
        agent_id = item.get("agent_id") or await coordinator.root_agent_id()
        error = None
        delivered = False
        if not message:
            error = "empty message"
        elif not isinstance(agent_id, str):
            error = "no agent is running yet"
        else:
            delivered = await coordinator.steer(agent_id, operator_message(message))
            if not delivered:
                error = "the agent has already finished"
        outcome = {
            **item,
            "id": steer_id,
            "agent_id": agent_id if isinstance(agent_id, str) else None,
            "message": message,
            "status": "delivered" if delivered else "rejected",
            "error": error,
            "processed_at": datetime.now(UTC).isoformat(),
        }
        write_json_atomic(folder / DONE_DIR_NAME / f"{steer_id}.json", outcome)
        with contextlib.suppress(OSError):
            path.unlink()
        handled += 1
    return handled


async def watch_operator_inbox(
    coordinator: AgentCoordinator, run_dir: Path, *, interval: float = 1.0
) -> None:
    """Poll the inbox until cancelled."""
    while True:
        try:
            await process_inbox_once(coordinator, run_dir)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("operator inbox poll failed")
        await asyncio.sleep(interval)


__all__ = [
    "DONE_DIR_NAME",
    "INBOX_DIR_NAME",
    "MAX_MESSAGE_CHARS",
    "OPERATOR_PREFIX",
    "inbox_dir",
    "operator_message",
    "process_inbox_once",
    "watch_operator_inbox",
    "write_json_atomic",
]
