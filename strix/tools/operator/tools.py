"""Operator tools: Thunderline replies, live operator input, TOTP codes.

``reply_to_operator`` answers a Thunderline chat message (the API shows it in
the chat). ``request_operator_input`` pauses only the calling agent until the
operator types an answer in the web app (a one-time password sent by SMS or
mail, a CAPTCHA, a choice) or the timeout passes. ``generate_totp`` makes a
code from the target's TOTP secret, which the engine gets through the
``SENKO_TOTP_SECRET`` environment variable so the secret never enters the
conversation.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import hmac
import json
import logging
import os
import secrets
import struct
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

from agents import RunContextWrapper, function_tool

from strix.core.agents import coordinator_from_context
from strix.core.operator_inbox import (
    close_answer_slot,
    open_answer_slot,
    outbox_dir,
    requests_dir,
    write_json_atomic,
)
from strix.report.state import get_global_report_state


if TYPE_CHECKING:
    from pathlib import Path

    from agents import Tool


logger = logging.getLogger(__name__)

TOTP_ENV = "SENKO_TOTP_SECRET"
MAX_REPLY_CHARS = 4000
MIN_WAIT_S = 20
MAX_WAIT_S = 600
DEFAULT_WAIT_S = 120


def _ctx(ctx: RunContextWrapper) -> dict[str, Any]:
    return ctx.context if isinstance(ctx.context, dict) else {}


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _run_dir() -> Path | None:
    state = get_global_report_state()
    return state.get_run_dir() if state is not None else None


async def _identity(ctx: RunContextWrapper) -> tuple[str | None, str | None]:
    inner = _ctx(ctx)
    agent_id = inner.get("agent_id")
    coordinator = coordinator_from_context(inner)
    name = None
    if coordinator is not None and isinstance(agent_id, str):
        async with coordinator._lock:
            name = coordinator.names.get(agent_id)
    return (agent_id if isinstance(agent_id, str) else None), name


def _result(**fields: Any) -> str:
    return json.dumps(fields, ensure_ascii=False, default=str)


@function_tool
async def reply_to_operator(
    ctx: RunContextWrapper, message: str, reply_to: str | None = None
) -> str:
    """Send a short message to the human operator watching this scan in Senko.

    Use it to answer an ``[Operator message via Thunderline]`` (pass its id as
    ``reply_to``): what you are doing now, what you found, or what you changed
    after they added or removed work. Keep it to a few sentences of plain
    text, then carry on with the scan. Do not use it for routine progress
    narration nobody asked for.
    """
    run_dir = _run_dir()
    text = message.strip()[:MAX_REPLY_CHARS]
    if run_dir is None:
        return _result(success=False, error="No operator channel in this run.")
    if not text:
        return _result(success=False, error="Write a message.")
    agent_id, name = await _identity(ctx)
    reply_id = f"rp_{secrets.token_hex(6)}"
    write_json_atomic(
        outbox_dir(run_dir) / f"{reply_id}.json",
        {
            "id": reply_id,
            "agent_id": agent_id,
            "agent_name": name,
            "reply_to": reply_to,
            "message": text,
            "created_at": _now(),
        },
    )
    return _result(success=True, delivered=True, note="The operator can read it now.")


@function_tool
async def request_operator_input(
    ctx: RunContextWrapper,
    question: str,
    kind: Literal["otp", "captcha", "text"] = "otp",
    timeout_seconds: int = DEFAULT_WAIT_S,
) -> str:
    """Ask the human operator for something only they can give, and wait.

    Use it when you are blocked on a second factor you cannot produce
    yourself: an OTP sent by SMS / e-mail / an authenticator app, a CAPTCHA,
    or a confirmation the operator must make. Trigger the code first (e.g.
    submit the login form so the SMS is sent), then call this right away:
    codes expire in about a minute. The operator gets a popup with a
    countdown. Only YOU pause; other agents keep working.

    Returns ``answered`` with ``value`` (use it immediately), or ``timeout``.
    On timeout, do not ask again soon: continue with the work that needs no
    login (unauthenticated testing) and note the blocker in your report.

    Args:
        question: What you need, e.g. "Enter the 6-digit OTP sent to the test
            account's phone for https://app.example.com/login".
        kind: ``otp``, ``captcha`` or ``text``.
        timeout_seconds: How long to wait (20-600, default 120).
    """
    run_dir = _run_dir()
    if run_dir is None:
        return _result(success=False, error="No operator is attached to this run.")
    wait = max(MIN_WAIT_S, min(int(timeout_seconds or DEFAULT_WAIT_S), MAX_WAIT_S))
    agent_id, name = await _identity(ctx)
    request_id = f"rq_{secrets.token_hex(6)}"
    created = datetime.now(UTC)
    record: dict[str, Any] = {
        "id": request_id,
        "agent_id": agent_id,
        "agent_name": name,
        "question": question.strip()[:1000] or "The agent needs your input.",
        "kind": kind,
        "status": "pending",
        "created_at": created.isoformat(timespec="seconds"),
        "expires_at": (created + timedelta(seconds=wait)).isoformat(timespec="seconds"),
        "timeout_seconds": wait,
    }
    path = requests_dir(run_dir) / f"{request_id}.json"
    future = open_answer_slot(request_id)
    write_json_atomic(path, record)
    logger.info("operator input requested: %s (%ss) by %s", request_id, wait, agent_id)
    try:
        value = await asyncio.wait_for(future, wait)
    except TimeoutError:
        write_json_atomic(path, {**record, "status": "timeout", "closed_at": _now()})
        return _result(
            success=True,
            status="timeout",
            note=(
                "The operator did not answer in time. Do not ask again soon: continue "
                "with work that needs no login and note the blocker."
            ),
        )
    except asyncio.CancelledError:
        with contextlib.suppress(OSError):
            write_json_atomic(path, {**record, "status": "cancelled", "closed_at": _now()})
        raise
    finally:
        close_answer_slot(request_id)
    # The answer itself is never written to disk by the engine.
    write_json_atomic(path, {**record, "status": "answered", "closed_at": _now()})
    return _result(success=True, status="answered", value=value)


def totp_code(secret: str, *, at: float | None = None, digits: int = 6, step: int = 30) -> str:
    """RFC 6238 TOTP (HMAC-SHA1), as authenticator apps compute it."""
    clean = "".join(secret.split()).upper()
    key = base64.b32decode(clean + "=" * (-len(clean) % 8))
    counter = int((time.time() if at is None else at) // step)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(number % 10**digits).zfill(digits)


@function_tool
async def generate_totp() -> str:
    """Generate the current 6-digit TOTP code for the target's test account.

    The target was set up with the account's authenticator (TOTP) secret, so
    when its login asks for an authenticator code, call this and type the
    code at once. Codes change every 30 seconds; if one is rejected, call
    again for a fresh code (``seconds_left`` tells you how long it is valid).
    """
    secret = os.environ.get(TOTP_ENV, "")
    if not secret:
        return _result(success=False, error="No TOTP secret is configured for this target.")
    try:
        code = totp_code(secret)
    except (ValueError, TypeError):
        return _result(success=False, error="The configured TOTP secret is not valid base32.")
    return _result(success=True, code=code, seconds_left=30 - int(time.time()) % 30)


def operator_tools() -> tuple[Tool, ...]:
    """The tools a headless run registers for its agents."""
    tools: list[Tool] = [reply_to_operator, request_operator_input]
    if os.environ.get(TOTP_ENV):
        tools.append(generate_totp)
    return tuple(tools)
