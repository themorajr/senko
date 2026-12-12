"""Senko worker mode: one Blackboard task per engine run, then a handoff.

Senko's blackboard mode runs Strix as a *worker*: the engine takes exactly one
task from the run's shared Blackboard, does it hands-on with Strix's normal
tools, prompt, skills and Safe-PoC reporting, records facts and leads on the
board as it goes, and ends with ``finish_task`` (a handoff). The process then
exits, so every task starts with a fresh context. The planner (Senko API) decides
the next tasks from the handoffs.

What changes compared with a classic Strix run (``worker_scan_kwargs``):

1. The root agent is prompted as a hands-on agent, not an orchestrator, plus the
   worker rules and the task brief (``root_as_worker`` + ``root_instructions_override``).
2. It cannot spawn, message, wait for or stop sub-agents: the planner does that.
3. Its lifecycle tool is ``finish_task`` instead of ``finish_scan``; the Blackboard
   tools are registered.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from strix.tools.blackboard.client import read_task_brief, worker_env
from strix.tools.blackboard.evidence import evidence_tools
from strix.tools.blackboard.identity import identity_tools
from strix.tools.blackboard.library import library_tools
from strix.tools.blackboard.mission import mission_enabled, mission_scan_kwargs, mission_tools
from strix.tools.blackboard.scan_import import scan_tools
from strix.tools.blackboard.sentinel import sentinel_tools, verify_enabled, verify_scan_kwargs
from strix.tools.blackboard.tools import finish_task, record_facts, record_lead, search_blackboard


if TYPE_CHECKING:
    from collections.abc import Sequence

    from agents import Tool


# Multi-agent tools a worker must not have: the planner hands out the work.
SPAWN_TOOLS = frozenset(
    {
        "create_agent",
        "wait_for_agents",
        "send_message_to_agent",
        "stop_agent",
        "view_agent_graph",
        "agent_finish",
    }
)

WORKER_RULES = """\
# Senko worker mode

You are a Senko WORKER. You carry out exactly ONE task from this run's shared
Blackboard, hands-on, and then hand it back. A planner reads your handoff and decides
what happens next; another worker may continue from your handoff with a fresh context.
These rules override anything above about the root agent, orchestration or sub-agents:

- Do the work yourself, with your own tools. There are no sub-agents in this mode:
  create_agent, wait_for_agents, send_message_to_agent and agent_finish do not exist.
  Wherever the methodology above says to spawn or delegate, do that part yourself if it
  belongs to your task, or put it in next_steps of finish_task if it does not.
- Stay on your task. Other leads you notice go to record_lead or next_steps; do not
  chase them in this task.
- Record facts as you confirm them with record_facts: endpoints and parameters,
  technologies and versions, hosts and services, accounts or sessions you obtained, how
  authentication works. The planner plans from facts; record them as you go.
- A suspected vulnerability you will not prove in this task: record_lead. A
  vulnerability you proved with a Safe PoC: file it with the vulnerability report tool
  as usual; it reaches the Blackboard by itself. Do not re-report what the board
  already lists.
- Use search_blackboard before repeating work: it searches facts, findings and the raw
  logs of earlier workers.
- End with finish_task, exactly once; it is the only way to stop. status done (task
  answered), partial (more to do, e.g. the turn budget is running out) or blocked (needs
  a decision, a human, credentials or 2FA, approval, or a WAF / rate limit stops you).
  List what you tried and concrete next steps. When the turn-budget warning comes, stop
  and call finish_task with status partial: an unfinished task is fine, a lost handoff
  is not.
"""


def worker_tools() -> tuple[Tool, ...]:
    """Tools registered for every agent of a worker or mission run (incl. the tool library)."""
    return (
        record_facts,
        record_lead,
        search_blackboard,
        *library_tools(),
        *evidence_tools(),
        *scan_tools(),
        *identity_tools(),
    )


def _without_spawn_tools(*, is_root: bool, skills: list[str], tools: Sequence[Tool]) -> list[Tool]:
    del is_root, skills
    return [t for t in tools if getattr(t, "name", "") not in SPAWN_TOOLS]


def worker_instructions(brief: str) -> str:
    brief = brief.strip() or (
        "## Your task\nThe task brief is missing. Call finish_task with status blocked and "
        "blocker 'task brief missing'."
    )
    return f"{WORKER_RULES}\n{brief}\n"


def worker_scan_kwargs() -> dict[str, Any] | None:
    """Extra ``run_strix_scan`` arguments for a worker run, or None for a classic run."""
    if worker_env() is None or mission_enabled() or verify_enabled():
        return None
    return {
        "root_finish_tool": finish_task,
        "root_instructions_override": worker_instructions(read_task_brief()),
        "root_as_worker": True,
        "select_tools": _without_spawn_tools,
    }


__all__ = [
    "SPAWN_TOOLS",
    "WORKER_RULES",
    "finish_task",
    "mission_scan_kwargs",
    "mission_tools",
    "record_facts",
    "record_lead",
    "search_blackboard",
    "sentinel_tools",
    "verify_scan_kwargs",
    "worker_scan_kwargs",
    "worker_tools",
]
