"""Display names of the mission roles (STEP 7E).

What the operator sees: Nexus leads, Cortex plans, Strikers test, the Sentinel
verifies, the team shares the Grid and every finished piece of work ends with a
Relay. Code, the database and the engine keep their internal names (main,
planner, worker, verifier, board, handoff) so upstream Strix merges stay easy;
engine agent names still start with "Planner" / "Verifier" because the mission
policy assigns roles by that prefix. Rename here (and in the web app's roles.ts)
only.
"""

from __future__ import annotations

from typing import Any

from strix.tools.blackboard.mission import PLANNER_NAME, VERIFIER_NAME


ROLE_LABELS = {
    "main": "Nexus",
    "planner": "Cortex",
    "worker": "Striker",
    "verifier": "Sentinel",
    "operator": "You",
}
GRID = "Grid"
RELAY = "Relay"
_ENGINE_PREFIX = {"planner": PLANNER_NAME, "verifier": VERIFIER_NAME}


def display_name(name: str, role: str) -> str:
    """An agent's name as shown: "Planner 2" -> "Cortex 2", root -> "Nexus"."""
    if role == "main":
        return ROLE_LABELS["main"]
    prefix = _ENGINE_PREFIX.get(role)
    if prefix and name.startswith(prefix):
        return ROLE_LABELS[role] + name[len(prefix) :]
    return name


def rename_agents(value: Any, names: dict[str, str]) -> Any:
    """Swap agent names for their display names in a log/chat/request payload."""
    if not names:
        return value
    if isinstance(value, list):
        return [rename_agents(v, names) for v in value]
    if not isinstance(value, dict):
        return value
    out = {k: rename_agents(v, names) for k, v in value.items()}
    agent_id = out.get("agent_id")
    if isinstance(agent_id, str) and agent_id in names and "agent_name" in out:
        out["agent_name"] = names[agent_id]
    own_id = out.get("id")
    if isinstance(own_id, str) and own_id in names and "name" in out:
        out["name"] = names[own_id]
    return out


__all__ = ["GRID", "RELAY", "ROLE_LABELS", "display_name", "rename_agents"]
