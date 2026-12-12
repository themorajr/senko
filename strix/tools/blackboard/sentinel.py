"""Senko on-demand Sentinel: one engine run that verifies ONE Grid finding.

The operator picks a finding on the Grid (a suspected lead or a filed report that no
Sentinel checked) and Senko starts a small run with ``SENKO_VERIFY=1``. Its root agent
is the Sentinel itself: no team, no spawning. Its brief (``SENKO_WORKER_TASK_FILE``)
holds the finding and what the original Striker did; it reproduces the issue with a
Safe PoC and ends with ``sentinel_verdict`` (verified / unverified / false_positive).

The run's Blackboard token belongs to a verify task on the *original* run's Grid, so
facts, searches, the tool library and the verdict all land on that Grid.
"""

from __future__ import annotations

import json
import logging
import os
from typing import TYPE_CHECKING, Any, Literal

from agents import RunContextWrapper, function_tool

from strix.report.state import get_global_report_state
from strix.tools.blackboard.client import post, read_task_brief, worker_env
from strix.tools.blackboard.evidence import MISSING_PROOF, TrafficRef


if TYPE_CHECKING:
    from collections.abc import Sequence

    from agents import Tool


logger = logging.getLogger(__name__)

VERIFY_ENV = "SENKO_VERIFY"

# The Sentinel works alone: no sub-agents, and its run ends with the verdict.
SENTINEL_DROPPED = frozenset(
    {
        "create_agent",
        "wait_for_agents",
        "send_message_to_agent",
        "stop_agent",
        "view_agent_graph",
        "agent_finish",
        "finish_task",
        "handover_planner",
        "verify_finding",
    }
)

SENTINEL_RULES = """\
# Senko: you are the SENTINEL (on-demand verification)

The operator asked you to verify ONE finding from an earlier mission. You did not find
it; do not trust it. The brief below says what the original Striker did and saw: use it
to understand the claim, then reproduce it yourself, independently, hands-on with your
tools. These rules override anything above about the root agent, orchestration or
sub-agents: you work alone, there are no sub-agents.

- Safe PoC only: the smallest harmless request that proves the issue (read a version
  string, reflect a marker, compare two responses, read your own data). No data
  changes, no destructive payloads, no denial of service, no access to other users'
  real data, no persistence. Stay inside the scope; the scope guard blocks the rest.
- Stay on this one finding. Other issues you notice: record_lead, do not chase them.
- search_blackboard searches the earlier mission's facts, findings and logs. The tool
  library (list_tools, view_tool, run_tool) may hold the script the Striker used; read
  it before you run it, and keep your check independent.
- If you verify a finding that was only SUSPECTED (the brief says whether it was filed),
  file it with the vulnerability report tool first, with your Safe PoC, so it reaches
  the operator's Findings. A finding that was already filed must not be filed again.
- End with sentinel_verdict, exactly once; it is the only way to finish:
  verified (reproduced, impact seen), false_positive (it does not reproduce and you
  understand why the claim was wrong) or unverified (you could not decide: login
  needed, WAF, rate limit, out of turns). Give the evidence: requests and responses,
  trimmed. A verified verdict must name traffic_refs: the proxy request id of your
  reproduction (role verification) and of a normal request for comparison (role
  baseline); Senko snapshots them as the finding's proof. When the turn-budget
  warning comes, stop and give your verdict (unverified if you could not finish).
"""


def verify_enabled() -> bool:
    return os.environ.get(VERIFY_ENV, "").strip() in ("1", "true", "yes")


def _sentinel_tools(*, is_root: bool, skills: list[str], tools: Sequence[Tool]) -> list[Tool]:
    del is_root, skills
    return [t for t in tools if getattr(t, "name", "") not in SENTINEL_DROPPED]


@function_tool(timeout=60)
async def sentinel_verdict(
    ctx: RunContextWrapper,
    verdict: Literal["verified", "unverified", "false_positive"],
    evidence: str,
    summary: str,
    traffic_refs: list[TrafficRef] | None = None,
) -> str:
    """Give your verdict on the finding and stop. Your ONLY way to finish.

    Args:
        verdict: verified (you reproduced it and saw the impact), false_positive (it
            does not reproduce and the claim was wrong) or unverified (you could not
            decide: blocked, login needed, WAF, out of turns).
        evidence: The Safe PoC requests and responses (trimmed), or what blocked you.
        summary: One or two sentences for the operator: what you did and concluded.
        traffic_refs: The proxy request ids of your reproduction (role verification)
            and a baseline (role baseline). Required for verified; Senko keeps
            snapshots of them as the finding's evidence.
    """
    del ctx
    if not evidence.strip() or not summary.strip():
        return json.dumps({"success": False, "error": "give the evidence and a summary"})
    if verdict == "verified" and not traffic_refs:
        return json.dumps({"success": False, "error": MISSING_PROOF})
    payload = {
        "verdict": verdict,
        "evidence": evidence[:8000],
        "summary": summary[:2000],
    }
    sent: dict[str, Any] = {"success": True}
    if worker_env() is not None:
        sent = await post("verify", payload)
        if not sent.get("success"):
            return json.dumps(sent)
    report_state = get_global_report_state()
    if report_state is not None:
        report_state.update_scan_final_fields(
            executive_summary=f"Sentinel verdict: {verdict.replace('_', ' ')}. {summary.strip()}",
            methodology="Independent reproduction with a Safe PoC.",
            technical_analysis=evidence.strip()[:8000],
            recommendations="-",
        )
    logger.info("sentinel_verdict: %s", verdict)
    return json.dumps(
        {
            "success": True,
            "scan_completed": True,
            "message": f"Verdict recorded ({verdict}). The Sentinel stops now.",
        }
    )


def sentinel_instructions(brief: str) -> str:
    brief = brief.strip() or (
        "## The finding\nThe brief is missing. Call sentinel_verdict with verdict "
        "unverified and evidence 'brief missing'."
    )
    return f"{SENTINEL_RULES}\n{brief}\n"


def verify_scan_kwargs() -> dict[str, Any] | None:
    """Extra ``run_strix_scan`` arguments for an on-demand Sentinel run, or None."""
    if not verify_enabled():
        return None
    return {
        "root_finish_tool": sentinel_verdict,
        "root_instructions_override": sentinel_instructions(read_task_brief()),
        "root_as_worker": True,
        "select_tools": _sentinel_tools,
    }


def sentinel_tools() -> tuple[Tool, ...]:
    return (sentinel_verdict,)


__all__ = [
    "SENTINEL_RULES",
    "sentinel_tools",
    "sentinel_verdict",
    "verify_enabled",
    "verify_scan_kwargs",
]
