"""Outcome numbers of one finished run (v0.9.0i), for Compare runs and the benchmark.

What a run produced and what it cost, beyond the coverage ledger: findings by the
operator's status, how many carry saved evidence, cost per finding, how many agents
and tool calls it took, how many tool calls failed and how many Strikers the loop
guard stopped. The engine's event stream is read once per finished run and cached.
"""

from __future__ import annotations

import json
import logging
import threading
from typing import TYPE_CHECKING, Any

from senko.api.findings import STATUSES, finding_key
from strix.interface.viewer.transcript import build_run_state


if TYPE_CHECKING:
    from pathlib import Path


logger = logging.getLogger(__name__)

_CACHE: dict[tuple[str, str], dict[str, int]] = {}
_LOCK = threading.Lock()
_FAILED = ('"success": false', "'success': false", '"error":', "traceback")


def _failed(result: Any) -> bool:
    if isinstance(result, dict):
        return result.get("success") is False or bool(result.get("error"))
    text = (result if isinstance(result, str) else json.dumps(result, default=str))[:2000]
    return any(mark in text.lower() for mark in _FAILED)


def activity(run_dir: Path | None, stamp: str) -> dict[str, int]:
    """Agents, tool calls and failed tool calls of a run (cached per run dir + end time)."""
    empty = {"agents": 0, "tool_calls": 0, "tool_errors": 0}
    if run_dir is None:
        return empty
    key = (str(run_dir), stamp)
    with _LOCK:
        if key in _CACHE:
            return _CACHE[key]
    try:
        state = build_run_state(run_dir)
    except Exception:  # noqa: BLE001 - a run dir we cannot read just has no numbers
        logger.warning("cannot read the events of %s", run_dir, exc_info=True)
        return empty
    tools = [e for e in state.get("events", []) if e.get("type") == "tool"]
    numbers = {
        "agents": len(state.get("agents") or []),
        "tool_calls": len(tools),
        "tool_errors": sum(
            1
            for e in tools
            if (e.get("data") or {}).get("result") is not None
            and _failed((e.get("data") or {})["result"])
        ),
    }
    if stamp:  # only a finished run's numbers stay the same
        with _LOCK:
            _CACHE[key] = numbers
    return numbers


def run_outcome(
    run: dict[str, Any],
    run_dir: Path | None,
    *,
    states: dict[str, str],
    proofs: set[str],
    loops: int = 0,
    strikers: int = 0,
) -> dict[str, Any]:
    """``states``: finding key -> operator status; ``proofs``: keys with saved evidence."""
    findings = run.get("findings") or []
    by_status = dict.fromkeys(STATUSES, 0)
    with_evidence = 0
    for finding in findings:
        if finding.get("verification") == "false_positive":
            by_status["false_positive"] += 1
            continue
        key = str(finding.get("fkey") or finding_key(finding))
        status = states.get(key, "open")
        by_status[status if status in by_status else "open"] += 1
        if key in proofs:
            with_evidence += 1
    real = sum(by_status[s] for s in ("open", "retest", "fixed", "accepted_risk"))
    cost = float(run.get("cost_usd") or 0)
    return {
        "by_status": by_status,
        "with_evidence": with_evidence,
        "cost_per_finding": round(cost / real, 4) if real and cost else None,
        "loops_stopped": loops,
        "strikers": strikers,
        **activity(run_dir, str(run.get("ended_at") or "")),
    }


__all__ = ["activity", "run_outcome"]
