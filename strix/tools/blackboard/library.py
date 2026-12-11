"""Senko tool library: scripts agents save so the team can run them again.

``list_tools``  find saved tools (this mission's, earlier missions', other targets')
``view_tool``   read one tool's source and usage
``save_tool``   save a working script as a named tool, a new version, or a variant
                (``based_on``) of an existing tool adapted for this target
``run_tool``    run a saved tool inside this run's sandbox and get its output

The library lives in the Senko API (one library for all targets). A tool only ever
runs in the sandbox, through the same proxy as the agent's shell, and every run is
checked by the scope guard and the action approvals like a shell command.
"""

from __future__ import annotations

import asyncio
import io
import logging
import re
import shlex
import time
from pathlib import Path
from typing import Any, Literal

import requests
from agents import RunContextWrapper, function_tool

from strix.core.action_approvals import check_action
from strix.core.agents import coordinator_from_context
from strix.tools.blackboard import client


logger = logging.getLogger(__name__)

TOOLS_DIR = "/workspace/.senko-tools"
INTERPRETERS = {"python": ("python3", "py"), "bash": ("bash", "sh")}
DEFAULT_TIMEOUT_S = 120
MAX_TIMEOUT_S = 600
MAX_STDOUT = 12_000
MAX_STDERR = 4_000
_NAME_RE = re.compile(r"[^a-z0-9_-]+")


def _norm(name: str) -> str:
    return _NAME_RE.sub("_", str(name or "").strip().lower()).strip("_-")[:48]


def _ctx(ctx: RunContextWrapper) -> dict[str, Any]:
    return ctx.context if isinstance(ctx.context, dict) else {}


async def _agent_name(ctx: RunContextWrapper) -> str:
    inner = _ctx(ctx)
    agent_id = inner.get("agent_id")
    coordinator = coordinator_from_context(inner)
    if coordinator is not None and isinstance(agent_id, str):
        async with coordinator._lock:
            name = coordinator.names.get(agent_id)
        if name:
            return str(name)
    return str(agent_id or "agent")


async def _send(path: str, body: dict[str, Any]) -> dict[str, Any]:
    """POST to the library without spooling: the agent must know if it failed."""
    try:
        result = await asyncio.to_thread(client._call, "POST", path, body=body)
    except (requests.RequestException, RuntimeError, ValueError) as exc:
        return {"success": False, "error": f"tool library unreachable: {exc}"}
    return result if isinstance(result, dict) else {"success": False}


def _tail(data: bytes, limit: int) -> str:
    text = data.decode("utf-8", errors="replace")
    return text if len(text) <= limit else f"[... {len(text) - limit} chars cut]\n" + text[-limit:]


@function_tool
async def list_tools(ctx: RunContextWrapper, query: str = "") -> str:
    """Find saved tools in the team's tool library before you write a script.

    The library holds scripts other agents saved: in this mission, in earlier
    missions, and on other targets (a tool made for another site often works here
    with different arguments). Tools made on this target come first. Each entry has
    the description, usage (arguments), who made it and how often it worked.

    Args:
        query: Words to search in names, descriptions, usage and tags, e.g.
            "jwt", "sqli login", "idor numeric id". Empty lists the most used tools.
    """
    del ctx
    return client.dumps(await client.get("tools", {"q": query}))


@function_tool
async def view_tool(ctx: RunContextWrapper, name: str) -> str:
    """Read a saved tool's source and usage.

    Read it before you adapt a tool for this target, and when you are not sure what
    it sends.
    """
    del ctx
    return client.dumps(await client.get(f"tools/{_norm(name)}"))


@function_tool(timeout=60)
async def save_tool(
    ctx: RunContextWrapper,
    name: str,
    description: str,
    language: Literal["python", "bash"],
    source: str,
    usage: str,
    tags: list[str] | None = None,
    based_on: str | None = None,
) -> str:
    """Save a script that worked as a reusable tool in the team's library.

    Save a script when it could help again: a fuzzer for one kind of parameter, a
    login or session helper, a token forger or decoder, a response parser, a PoC
    request builder. Other agents (now, in later missions and on other targets) find it
    with list_tools and run it with run_tool.

    Make it reusable: take the target URL, parameters, cookies, tokens and credentials
    as command-line arguments (argparse, or $1 $2 in bash); never hard-code secrets or
    one site's URL. Print a short, clear result. Keep it safe: no destructive actions,
    no denial of service.

    Saving an existing name makes a new version of that tool (the old one is kept), so
    only reuse a name to improve the same tool. To adapt another tool for a site with
    a different structure, save it under a new name with ``based_on`` set to the
    original's name.

    Args:
        name: Short snake_case name, e.g. "jwt_none_forge", "idor_id_walker".
        description: What it does and when to use it, in one or two sentences.
        language: python (python3) or bash.
        source: The whole script.
        usage: How to call it: the arguments and an example, e.g.
            "--url URL --param NAME [--cookie C]  e.g. --url https://x/item --param id".
        tags: A few keywords, e.g. ["sqli", "login"].
        based_on: Name of the tool you adapted this one from, if any.
    """
    agent = await _agent_name(ctx)
    payload = {
        "name": name,
        "description": description,
        "language": language,
        "source": source,
        "usage": usage,
        "tags": tags or [],
        "based_on": based_on or "",
        "agent": agent,
    }
    # Scripts name hosts in code (requests.get, os.path): the guard checks their URLs.
    blocked = await check_action(ctx, "save_tool", payload)
    if blocked is not None:
        return blocked
    return client.dumps(await _send("tools", payload))


@function_tool(timeout=MAX_TIMEOUT_S + 60)
async def run_tool(
    ctx: RunContextWrapper,
    name: str,
    args: str = "",
    timeout_s: int = DEFAULT_TIMEOUT_S,
) -> str:
    """Run a saved tool from the library in your sandbox and get its output.

    The tool runs like a command in your shell (same proxy, same scope rules), with
    ``args`` as its command-line arguments. Use list_tools to find tools and
    view_tool to read one first. The run is counted on the tool (worked / failed) so
    the team knows which tools are reliable.

    Args:
        name: The tool's name from list_tools.
        args: Command-line arguments, shell-quoted, e.g.
            "--url https://app.example.com/item --param id".
        timeout_s: Seconds before the run is stopped (10-600, default 120).
    """
    tool = await client.get(f"tools/{_norm(name)}")
    if not tool.get("success"):
        return client.dumps(tool)
    try:
        argv = shlex.split(args or "")
    except ValueError as exc:
        return client.dumps({"success": False, "error": f"args are not valid shell words: {exc}"})
    language = str(tool.get("language") or "")
    if language not in INTERPRETERS:
        return client.dumps({"success": False, "error": f"unsupported language {language!r}"})
    interpreter, ext = INTERPRETERS[language]
    source = str(tool.get("source") or "")
    tool_name = str(tool.get("name") or _norm(name))
    path = f"{TOOLS_DIR}/{tool_name}.{ext}"
    command = shlex.join([interpreter, path, *argv])
    blocked = await check_action(
        ctx, "run_tool", {"name": tool_name, "cmd": command, "args": args, "source": source}
    )
    if blocked is not None:
        return blocked
    session = _ctx(ctx).get("sandbox_session")
    if session is None:
        return client.dumps({"success": False, "error": "no sandbox in this context"})
    timeout = max(10, min(int(timeout_s or DEFAULT_TIMEOUT_S), MAX_TIMEOUT_S))
    started = time.monotonic()
    timed_out = False
    try:
        await session.exec("mkdir", "-p", TOOLS_DIR, shell=False, timeout=30)
        await session.write(Path(path), io.BytesIO(source.encode("utf-8")))
        result = await session.exec(interpreter, path, *argv, shell=False, timeout=timeout)
        exit_code: int | None = int(result.exit_code)
        stdout, stderr = result.stdout, result.stderr
    except Exception as exc:  # noqa: BLE001 - sandbox errors are reported to the agent
        timed_out = "timeout" in type(exc).__name__.lower() or "timed out" in str(exc).lower()
        exit_code, stdout, stderr = None, b"", str(exc).encode("utf-8", errors="replace")
    ok = exit_code == 0
    seconds = round(time.monotonic() - started, 1)
    agent = await _agent_name(ctx)
    await _send(f"tools/{tool_name}/used", {"ok": ok, "agent": agent})
    out: dict[str, Any] = {
        "success": ok,
        "tool": tool_name,
        "version": tool.get("version"),
        "command": command,
        "exit_code": exit_code,
        "seconds": seconds,
        "stdout": _tail(stdout, MAX_STDOUT),
        "stderr": _tail(stderr, MAX_STDERR),
    }
    if timed_out:
        out["error"] = f"stopped after {timeout}s; raise timeout_s or narrow the arguments"
    if not ok:
        out["hint"] = (
            "If the tool needs changes for this target, view_tool, fix it and save_tool "
            "(same name for a fix, a new name with based_on for a site-specific variant)."
        )
    return client.dumps(out)


def library_tools() -> tuple[Any, ...]:
    return (list_tools, view_tool, save_tool, run_tool)


__all__ = ["library_tools", "list_tools", "run_tool", "save_tool", "view_tool"]
