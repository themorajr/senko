"""How a Senko worker talks to the run's Blackboard.

The Senko API starts a worker with:

``SENKO_BLACKBOARD_URL``    ``<api>/api/worker/<task id>`` (reachable from the worker)
``SENKO_BLACKBOARD_TOKEN``  this task's token (sent as ``X-Senko-Worker-Token``)
``SENKO_WORKER_TASK_FILE``  the task brief (Markdown) written by the API

Writes that cannot reach the API (it restarted, a network hiccup) are spooled as
JSON files under ``<run dir>/.state/blackboard/``; the API imports them when the
worker ends, so a fact or a handoff is never lost.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import secrets
from pathlib import Path
from typing import Any

import requests

from strix.core.operator_inbox import write_json_atomic
from strix.core.paths import runtime_state_dir
from strix.report.state import get_global_report_state


logger = logging.getLogger(__name__)

URL_ENV = "SENKO_BLACKBOARD_URL"
TOKEN_ENV = "SENKO_BLACKBOARD_TOKEN"  # noqa: S105  # nosec B105 - env var name
TASK_FILE_ENV = "SENKO_WORKER_TASK_FILE"
TOKEN_HEADER = "X-Senko-Worker-Token"  # noqa: S105  # nosec B105 - header name
POOL_TASK_HEADER = "X-Senko-Pool-Task"
SPOOL_DIR_NAME = "blackboard"
# Striker pool (v0.9.0d): the Grid task of the Striker whose code is running. The
# dispatcher sets it while it spawns the Striker; asyncio copies it into the Striker's
# loop (and asyncio.to_thread into _call), so its writes name its task.
POOL_TASK: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "senko_pool_task", default=None
)
TIMEOUT_S = 15


def worker_env() -> tuple[str, str] | None:
    url = os.environ.get(URL_ENV, "").strip().rstrip("/")
    token = os.environ.get(TOKEN_ENV, "").strip()
    return (url, token) if url and token else None


def spool_dir(run_dir: Path) -> Path:
    return runtime_state_dir(run_dir) / SPOOL_DIR_NAME


def _spool(kind: str, payload: dict[str, Any]) -> bool:
    state = get_global_report_state()
    if state is None:
        return False
    name = f"{kind}-{secrets.token_hex(6)}.json"
    write_json_atomic(spool_dir(state.get_run_dir()) / name, {"kind": kind, "payload": payload})
    return True


def _call(method: str, path: str, *, body: Any = None, params: Any = None) -> Any:
    env = worker_env()
    if env is None:
        raise RuntimeError("not running as a Senko worker")
    url, token = env
    headers = {TOKEN_HEADER: token}
    pool_task = POOL_TASK.get()
    if pool_task:
        headers[POOL_TASK_HEADER] = pool_task
    resp = requests.request(
        method,
        f"{url}/{path}",
        json=body,
        params=params,
        headers=headers,
        timeout=TIMEOUT_S,
    )
    resp.raise_for_status()
    return resp.json()


async def post(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Send a write to the board; spool it to disk when the API can't be reached."""
    try:
        result = await asyncio.to_thread(_call, "POST", kind, body=payload)
    except (requests.RequestException, RuntimeError, ValueError) as exc:
        logger.warning("blackboard %s failed (%s); spooling to disk", kind, exc)
        if _spool(kind, payload):
            return {"success": True, "queued": True}
        return {"success": False, "error": f"blackboard unreachable: {exc}"}
    return result if isinstance(result, dict) else {"success": True}


async def get(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        result = await asyncio.to_thread(_call, "GET", path, params=params)
    except (requests.RequestException, RuntimeError, ValueError) as exc:
        return {"success": False, "error": f"blackboard unreachable: {exc}"}
    return result if isinstance(result, dict) else {"success": False}


def read_task_brief() -> str:
    path = os.environ.get(TASK_FILE_ENV, "").strip()
    if not path:
        return ""
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        logger.warning("worker task file %s is unreadable", path)
        return ""


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)
