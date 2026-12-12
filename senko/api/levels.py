"""Run levels: how many turns (``--max-turns``) each agent gets."""

from __future__ import annotations

from typing import Literal


RunLevel = Literal["low", "med", "high", "xhigh"]

RUN_LEVELS: dict[str, dict[str, object]] = {
    "low": {"label": "Low", "max_turns": 300, "needs_goal": False},
    "med": {"label": "Medium", "max_turns": 800, "needs_goal": False},
    "high": {"label": "High", "max_turns": 1500, "needs_goal": False},
    # xhigh keeps going until the goal is met or the run is stopped. The turn cap
    # is only a runaway backstop; Stop in the UI ends the run at any time.
    "xhigh": {"label": "X-High (goal)", "max_turns": 5000, "needs_goal": True},
}


def max_turns_for(level: str) -> int:
    value = RUN_LEVELS[level]["max_turns"]
    assert isinstance(value, int)
    return value
