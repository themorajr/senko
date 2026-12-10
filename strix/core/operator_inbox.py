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

Thunderline (two-way chat) rides the same channel:

- ``kind`` ``chat`` is an operator message an agent should answer; it is
  delivered like an instruction, with a note to reply through
  ``reply_to_operator``.
- ``kind`` ``answer`` carries ``request_id`` + ``value``: the operator's answer
  to an agent's ``request_operator_input`` (e.g. a one-time password). It
  resolves the waiting tool call in this process; the value is never written to
  the ``done`` record.
- Agents write to ``<run_dir>/.state/outbox/<id>.json`` (replies) and
  ``<run_dir>/.state/requests/<id>.json`` (open input requests, without the
  answer), which the Senko API reads.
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
OUTBOX_DIR_NAME = "outbox"
REQUESTS_DIR_NAME = "requests"
DONE_DIR_NAME = "done"
MAX_MESSAGE_CHARS = 8000
MAX_ANSWER_CHARS = 2000
OPERATOR_PREFIX = "[Operator instruction]"
CHAT_PREFIX = "[Operator message via Thunderline]"
INBOX_POLL_SECONDS = 0.4

# Open ``request_operator_input`` calls of this process, by request id.
_pending_answers: dict[str, asyncio.Future[str]] = {}
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def inbox_dir(run_dir: Path) -> Path:
    return runtime_state_dir(run_dir) / INBOX_DIR_NAME


def outbox_dir(run_dir: Path) -> Path:
    return runtime_state_dir(run_dir) / OUTBOX_DIR_NAME


def requests_dir(run_dir: Path) -> Path:
    return runtime_state_dir(run_dir) / REQUESTS_DIR_NAME


def operator_message(text: str) -> str:
    """The session text an agent receives for an operator instruction."""
    return f"{OPERATOR_PREFIX}\n{text.strip()}"


def chat_message(text: str, message_id: str) -> str:
    """The session text an agent receives for a Thunderline chat message."""
    return (
        f"{CHAT_PREFIX}\n{text.strip()}\n\n"
        f'(Answer the operator with reply_to_operator, reply_to="{message_id}": say '
        "briefly what you are doing or what you changed. If they add or remove work, "
        "update your todos / subagents accordingly, then carry on.)"
    )


def open_answer_slot(request_id: str) -> asyncio.Future[str]:
    """Register a pending operator-input request; the inbox resolves it."""
    future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    _pending_answers[request_id] = future
    return future


def close_answer_slot(request_id: str) -> None:
    future = _pending_answers.pop(request_id, None)
    if future is not None and not future.done():
        future.cancel()


def _deliver_answer(item: dict[str, Any]) -> str | None:
    """Hand an operator answer to its waiting tool call; returns an error or None."""
    request_id = str(item.get("request_id") or "")
    value = str(item.get("value") or "").strip()[:MAX_ANSWER_CHARS]
    future = _pending_answers.get(request_id)
    if not value:
        return "empty answer"
    if future is None or future.done():
        return "the agent is no longer waiting for this answer"
    future.set_result(value)
    return None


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
        kind = str(item.get("kind") or "steer")
        if kind == "answer":
            error = _deliver_answer(item)
            outcome = {
                "id": steer_id,
                "kind": "answer",
                "request_id": item.get("request_id"),
                "created_at": item.get("created_at"),
                "status": "rejected" if error else "delivered",
                "error": error,
                "processed_at": datetime.now(UTC).isoformat(),
            }
            write_json_atomic(folder / DONE_DIR_NAME / f"{steer_id}.json", outcome)
            with contextlib.suppress(OSError):
                path.unlink()
            handled += 1
            continue
        message = str(item.get("message") or "").strip()[:MAX_MESSAGE_CHARS]
        agent_id = item.get("agent_id") or await coordinator.root_agent_id()
        error = None
        delivered = False
        if not message:
            error = "empty message"
        elif not isinstance(agent_id, str):
            error = "no agent is running yet"
        else:
            text = chat_message(message, steer_id) if kind == "chat" else operator_message(message)
            delivered = await coordinator.steer(agent_id, text)
            if not delivered:
                error = "the agent has already finished"
        outcome = {
            **item,
            "id": steer_id,
            "agent_id": agent_id if isinstance(agent_id, str) else None,
            "kind": kind,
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
    coordinator: AgentCoordinator, run_dir: Path, *, interval: float = INBOX_POLL_SECONDS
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
    "CHAT_PREFIX",
    "DONE_DIR_NAME",
    "INBOX_DIR_NAME",
    "MAX_ANSWER_CHARS",
    "MAX_MESSAGE_CHARS",
    "OPERATOR_PREFIX",
    "OUTBOX_DIR_NAME",
    "REQUESTS_DIR_NAME",
    "chat_message",
    "close_answer_slot",
    "inbox_dir",
    "open_answer_slot",
    "operator_message",
    "outbox_dir",
    "process_inbox_once",
    "requests_dir",
    "watch_operator_inbox",
    "write_json_atomic",
]
