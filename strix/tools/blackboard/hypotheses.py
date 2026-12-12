"""Senko hypothesis ledger (v0.9.0g): what Cortex believes about the target.

Cortex writes each idea it wants to test as a hypothesis on the Grid ("the order API
trusts the user id in the path"), links the tasks that test it, and closes it with a
reason once a Relay settles it: confirmed, refuted or abandoned. A closed hypothesis is
not tested again by accident: ``queue_tasks`` refuses a task that matches a refuted or
abandoned one unless the task says what is new (``new_evidence``). The ledger survives
a Cortex handover, so a successor does not repeat dead ends.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Literal

from agents import RunContextWrapper, function_tool
from pydantic import BaseModel, Field

from strix.tools.blackboard.client import _call, get, worker_env


if TYPE_CHECKING:
    from agents import Tool


HYPOTHESIS_TOOL_NAMES = frozenset({"record_hypotheses", "close_hypothesis", "list_hypotheses"})
MAX_PER_CALL = 6

HYPOTHESIS_RULES = """\
- HYPOTHESES: before you queue or assign work, write what you believe and want to test
  with record_hypotheses (one line each, e.g. "the order API trusts the user id in
  the path"), then pass the hypothesis id with the task (queue_tasks `hypothesis`, or
  name it in the agent's task). When a Relay settles one, close_hypothesis with the
  reason (confirmed / refuted / abandoned). Do not queue work on a refuted or abandoned
  hypothesis unless you have new evidence (queue_tasks `new_evidence`). list_hypotheses
  shows the ledger; read it after a handover.
"""


class Hypothesis(BaseModel):
    title: str = Field(description="One testable sentence about the target.")
    rationale: str = Field(default="", description="Why you believe it (facts, Relays).")


async def _post(path: str, body: dict[str, Any]) -> dict[str, Any]:
    import asyncio  # noqa: PLC0415

    try:
        result = await asyncio.to_thread(_call, "POST", path, body=body)
    except Exception as exc:  # noqa: BLE001 - the model sees the error
        return {"success": False, "error": f"Grid unreachable: {exc}"}
    return result if isinstance(result, dict) else {"success": False}


@function_tool(timeout=60)
async def record_hypotheses(ctx: RunContextWrapper, items: list[Hypothesis]) -> str:
    """Cortex only: write up to 6 hypotheses about the target on the Grid's ledger.

    Args:
        items: Each a one-line testable belief plus why you hold it.
    """
    del ctx
    if worker_env() is None:
        return json.dumps({"success": False, "error": "no Grid in this run"})
    if not items or len(items) > MAX_PER_CALL:
        return json.dumps({"success": False, "error": f"give 1 to {MAX_PER_CALL} hypotheses"})
    body = {"items": [i.model_dump() if isinstance(i, Hypothesis) else dict(i) for i in items]}
    return json.dumps(await _post("hypotheses", body))


@function_tool(timeout=60)
async def close_hypothesis(
    ctx: RunContextWrapper,
    hypothesis_id: str,
    status: Literal["confirmed", "refuted", "abandoned"],
    reason: str,
) -> str:
    """Cortex only: settle a hypothesis, with the reason (which Relay or fact showed it).

    Args:
        hypothesis_id: The hyp_... id.
        status: confirmed (shown true), refuted (shown false) or abandoned (not worth it).
        reason: One or two sentences naming the evidence.
    """
    del ctx
    if worker_env() is None:
        return json.dumps({"success": False, "error": "no Grid in this run"})
    if not reason.strip():
        return json.dumps({"success": False, "error": "give the reason"})
    path = f"hypotheses/{hypothesis_id.strip()}/close"
    return json.dumps(await _post(path, {"status": status, "reason": reason.strip()}))


@function_tool(timeout=60)
async def list_hypotheses(ctx: RunContextWrapper) -> str:
    """Cortex only: the Grid's hypothesis ledger (open first), with the tasks testing each."""
    del ctx
    if worker_env() is None:
        return json.dumps({"success": False, "error": "no Grid in this run"})
    data = await get("hypotheses")
    rows = data.get("hypotheses") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return json.dumps(data)
    order = {"open": 0, "confirmed": 1, "refuted": 2, "abandoned": 3}
    rows.sort(key=lambda h: order.get(str(h.get("status")), 9))
    slim = [
        {
            k: h.get(k)
            for k in ("id", "title", "status", "reason", "task_ids", "reopened")
            if h.get(k) not in (None, "", [], 0)
        }
        for h in rows
    ]
    return json.dumps({"success": True, "hypotheses": slim}, ensure_ascii=False)


def hypothesis_tools() -> tuple[Tool, ...]:
    return (record_hypotheses, close_hypothesis, list_hypotheses)


__all__ = ["HYPOTHESIS_RULES", "HYPOTHESIS_TOOL_NAMES", "hypothesis_tools"]
