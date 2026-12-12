"""Senko small-model mode: a sub-agent whose context fills up hands its task over.

With ``SENKO_SMALL_MODEL=1`` (LLM profile option "Small model"), every sub-agent's
context is measured before each LLM call. At ``SENKO_HANDOFF_AT`` (default 0.75 of
the size that would trigger compaction) the agent is told once to call
``hand_off_task``. That tool:

1. renames the agent to "<name> #1" (or keeps its "#n"),
2. saves the handover notes under ``<run dir>/.state/handoffs/``,
3. tells the parent (the Planner in mission runs) to spawn "<name> #2" with the
   original task + the notes, once #1 has finished,

and the agent then ends with ``agent_finish``. Root agents (Main / classic root)
and Planners are left alone: Planners already hand over with ``handover_planner``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import uuid
from pathlib import Path
from typing import Any

from agents import RunContextWrapper, Tool, function_tool

from strix.core.agents import coordinator_from_context
from strix.llm.compaction import context_fill
from strix.report.state import get_global_report_state


logger = logging.getLogger(__name__)

SMALL_MODEL_ENV = "SENKO_SMALL_MODEL"
HANDOFF_AT_ENV = "SENKO_HANDOFF_AT"
DEFAULT_HANDOFF_AT = 0.75
STEER_DELAY_S = 2.0
_SUFFIX = re.compile(r"^(?P<base>.*?)\s*#(?P<n>\d+)$")
_SKIP_PREFIXES = ("Planner",)
_nudged: set[str] = set()
_tasks: set[asyncio.Task[None]] = set()

HANDOFF_NUDGE = (
    "[Senko] Your context window is nearly full (this run uses a small model). Do not "
    "start new work. Call hand_off_task now with complete handover notes: your original "
    "task, what you tried and found (exact URLs, parameters, payloads, credentials or "
    "tokens in use), what is half done, and the next steps. Then call agent_finish. A "
    "successor agent continues from your notes."
)


def small_model_enabled() -> bool:
    return os.environ.get(SMALL_MODEL_ENV, "").strip().lower() in ("1", "true", "yes")


def _threshold() -> float:
    try:
        value = float(os.environ.get(HANDOFF_AT_ENV) or DEFAULT_HANDOFF_AT)
    except ValueError:
        return DEFAULT_HANDOFF_AT
    return min(max(value, 0.3), 0.95)


def split_name(name: str) -> tuple[str, int | None]:
    """ "JWT reuse #2" -> ("JWT reuse", 2); "JWT reuse" -> ("JWT reuse", None)."""
    match = _SUFFIX.match(name.strip())
    if match is None:
        return name.strip(), None
    return match.group("base").strip(), int(match.group("n"))


def _model(run_config: Any) -> str | None:
    model = getattr(run_config, "model", None)
    return model if isinstance(model, str) else None


def _tools_text(agent: Any) -> str:
    parts = [
        f"{getattr(t, 'name', '')} {getattr(t, 'description', '') or ''} "
        f"{getattr(t, 'params_json_schema', '') or ''}"
        for t in getattr(agent, "tools", []) or []
    ]
    return "\n".join(parts)


def _eligible(context: dict[str, Any]) -> bool:
    if context.get("parent_id") is None:
        return False
    coordinator = coordinator_from_context(context)
    agent_id = context.get("agent_id")
    if coordinator is None or not isinstance(agent_id, str):
        return False
    name = str(coordinator.names.get(agent_id) or "")
    return not name.startswith(_SKIP_PREFIXES)


async def on_context_fill(
    context: dict[str, Any], agent: Any, session: Any, run_config: Any
) -> None:
    """Before an LLM call: nudge a nearly full sub-agent to hand over (once)."""
    agent_id = context.get("agent_id")
    if not isinstance(agent_id, str) or agent_id in _nudged or not _eligible(context):
        return
    model = _model(run_config)
    if session is None or model is None:
        return
    instructions = getattr(agent, "instructions", None)
    fill = await context_fill(
        session,
        model=model,
        instructions=instructions if isinstance(instructions, str) else "",
        tools_text=_tools_text(agent),
    )
    if fill < _threshold():
        return
    _nudged.add(agent_id)
    logger.info("small-model handoff: %s context at %.0f%%", agent_id, fill * 100)
    coordinator = coordinator_from_context(context)
    task = asyncio.create_task(_steer_later(coordinator, agent_id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _steer_later(coordinator: Any, agent_id: str) -> None:
    await asyncio.sleep(STEER_DELAY_S)
    if not await coordinator.steer(agent_id, HANDOFF_NUDGE):
        logger.info("handoff nudge for %s not delivered (agent finished)", agent_id)


def _save_notes(agent_id: str, name: str, notes: str) -> str:
    state = get_global_report_state()
    if state is None:
        return ""
    folder = Path(state.get_run_dir()) / ".state" / "handoffs"
    try:
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{agent_id}.md"
        path.write_text(f"# Handover from {name}\n\n{notes}\n", encoding="utf-8")
    except OSError:
        logger.exception("could not save handover notes of %s", agent_id)
        return ""
    return str(path)


@function_tool(timeout=60)
async def hand_off_task(ctx: RunContextWrapper, notes: str) -> str:
    """Hand your task to a fresh successor agent because your context is full.

    Only call this when Senko tells you your context window is nearly full. You are
    renamed "<your name> #1" and your parent is asked to start "<your name> #2",
    which continues from your notes. Afterwards call agent_finish.

    Args:
        notes: Complete handover: your original task (verbatim), what you tried and
            found with exact URLs, parameters, payloads and credentials or tokens in
            use, what is half done, and the next concrete steps.
    """
    inner = ctx.context if isinstance(ctx.context, dict) else {}
    coordinator = coordinator_from_context(inner)
    agent_id = inner.get("agent_id")
    text = notes.strip()
    if coordinator is None or not isinstance(agent_id, str):
        return json.dumps({"success": False, "error": "no agent coordinator in context"})
    parent_id = coordinator.parent_of.get(agent_id)
    if parent_id is None:
        return json.dumps({"success": False, "error": "the root agent cannot hand off"})
    if len(text) < 40:
        return json.dumps({"success": False, "error": "write complete handover notes"})
    async with coordinator._lock:
        base, number = split_name(str(coordinator.names.get(agent_id) or "Agent"))
        number = number or 1
        own_name = f"{base} #{number}"
        coordinator.names[agent_id] = own_name
        task = str((coordinator.metadata.get(agent_id) or {}).get("task") or "")
    await coordinator._maybe_snapshot()
    successor = f"{base} #{number + 1}"
    saved = _save_notes(agent_id, own_name, text)
    message = (
        f"[Context handoff] Agent '{own_name}' ({agent_id}) filled its context window "
        "(small model) and is finishing now. As soon as it has finished (wait_for_agents), "
        f'spawn its successor with create_agent, name "{successor}", and this task:\n\n'
        f"Continue the work of '{own_name}'. Its original task:\n{task[:4000]}\n\n"
        f"Its handover notes:\n{text[:8000]}\n\n"
        "Do not redo what the notes say is done."
    )
    delivered = await coordinator.send(
        parent_id,
        {
            "id": f"msg_{uuid.uuid4().hex[:8]}",
            "from": agent_id,
            "content": message,
            "type": "instruction",
            "priority": "high",
        },
    )
    return json.dumps(
        {
            "success": True,
            "renamed_to": own_name,
            "successor": successor,
            "parent_told": delivered,
            "notes_file": saved,
            "note": f"Now call agent_finish with a short summary that says HANDOFF to {successor}.",
        }
    )


def handoff_tools() -> tuple[Tool, ...]:
    return (hand_off_task,) if small_model_enabled() else ()


__all__ = [
    "HANDOFF_NUDGE",
    "hand_off_task",
    "handoff_tools",
    "on_context_fill",
    "small_model_enabled",
    "split_name",
]
