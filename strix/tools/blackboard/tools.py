"""Blackboard tools of a Senko worker (worker mode only).

``record_facts``      what the worker learned about the target (the planner plans from facts)
``record_lead``       a suspected vulnerability not yet proven (proven ones go through the
                      normal Strix report tool with their Safe PoC)
``search_blackboard`` facts, findings and earlier workers' raw logs, by keyword
``finish_task``       the worker's only way to stop: writes the task's handoff
"""

from __future__ import annotations

import logging
from typing import Literal

from agents import RunContextWrapper, function_tool
from pydantic import BaseModel, Field

from strix.report.state import get_global_report_state
from strix.tools.blackboard import client


logger = logging.getLogger(__name__)

FactKind = Literal[
    "endpoint",
    "parameter",
    "tech",
    "host",
    "service",
    "account",
    "credential",
    "auth",
    "file",
    "note",
]
MAX_FACTS_PER_CALL = 40


class Fact(BaseModel):
    kind: FactKind = Field(description="What sort of fact this is.")
    value: str = Field(
        description=(
            "The fact itself, short and specific: 'POST /bank/doTransfer', "
            "'Apache Tomcat 7.0.x', 'param listAccounts on /bank/showAccount', "
            "'logged in as jsmith (session cookie in my log)'."
        )
    )
    detail: str | None = Field(
        default=None, description="Optional context: how it was found, what it is used for."
    )


@function_tool
async def record_facts(ctx: RunContextWrapper, facts: list[Fact]) -> str:
    """Put what you learned about the target on the shared Blackboard.

    Record facts as soon as you confirm them, not only at the end: endpoints
    and their parameters, technologies and versions, hosts and services,
    accounts or sessions you obtained, how authentication works, interesting
    files. The planner plans the next tasks from these facts, and later
    workers start from them instead of repeating your recon. Facts already on
    the board are merged (you get ``duplicate: true``). Batch several facts
    in one call.
    """
    del ctx
    items = [f.model_dump() for f in facts[:MAX_FACTS_PER_CALL] if f.value.strip()]
    if not items:
        return client.dumps({"success": False, "error": "Give at least one fact with a value."})
    return client.dumps(await client.post("facts", {"facts": items}))


@function_tool
async def record_lead(
    ctx: RunContextWrapper,
    title: str,
    endpoint: str,
    evidence: str,
    parameter: str | None = None,
    method: str | None = None,
    vuln_class: str | None = None,
    severity_guess: Literal["critical", "high", "medium", "low", "info"] = "medium",
) -> str:
    """Note a SUSPECTED vulnerability you have not proven yet.

    Use it for a lead you are not going to finish in this task (outside your
    task, out of turns), so the planner can give it to a worker. A vulnerability
    you proved with a Safe PoC is filed with the normal vulnerability report
    tool instead; it lands on the Blackboard by itself. Leads are merged by
    endpoint + parameter + vulnerability class.

    Args:
        title: e.g. "Possible SQL injection in login form".
        endpoint: URL or route, e.g. "POST /doLogin".
        evidence: What you saw that makes you suspect it (an error message,
            a timing difference, a reflected value).
        parameter: The input involved, e.g. "uid".
        method: HTTP method.
        vuln_class: Short class, e.g. "sqli", "xss", "idor", "ssrf".
        severity_guess: Your best guess if it is real.
    """
    del ctx
    payload = {
        "title": title,
        "endpoint": endpoint,
        "parameter": parameter,
        "method": method,
        "vuln_class": vuln_class,
        "severity": severity_guess,
        "summary": evidence,
    }
    return client.dumps(await client.post("findings", payload))


@function_tool
async def search_blackboard(
    ctx: RunContextWrapper,
    query: str,
    scope: Literal["run", "target"] = "run",
) -> str:
    """Search the Blackboard: facts, findings and the raw logs of earlier workers.

    Use it before repeating work: "what did recon find on /bank", "was the
    admin login tried", "session cookie". Log matches come back as short
    snippets with the artifact id they came from. ``scope="target"`` also
    searches earlier runs against the same target.
    """
    del ctx
    return client.dumps(await client.get("search", {"q": query, "scope": scope}))


@function_tool(timeout=60)
async def finish_task(
    ctx: RunContextWrapper,
    status: Literal["done", "partial", "blocked"],
    summary: str,
    tried: list[str],
    next_steps: list[str],
    blocker: str | None = None,
) -> str:
    """Hand your task back to the planner and stop. Your ONLY way to finish.

    Call it exactly once, at the end. The planner reads this handoff to decide
    what comes next, and a new worker may continue from it with a fresh
    context, so make it self-contained.

    Args:
        status: ``done`` when the task is fully answered; ``partial`` when there
            is more to do (turn budget nearly used, the task was bigger than
            expected); ``blocked`` when you need something you cannot get: a
            decision, a human (2FA you cannot get, CAPTCHA), credentials, or
            you are stopped by a WAF or rate limit, or the next step needs approval.
        summary: What you found and where things stand, in a few sentences.
        tried: What you tried and what happened, one item each
            ("UNION-based SQLi on /bank/queryxpath: filtered").
        next_steps: Concrete suggestions for the next worker, one item each
            ("Try time-based SQLi on POST /bank/doTransfer param amount").
        blocker: Required when status is blocked: what is in the way.
    """
    del ctx
    errors = []
    if not summary.strip():
        errors.append("summary cannot be empty")
    if status == "blocked" and not (blocker or "").strip():
        errors.append("say what blocks you in blocker")
    if errors:
        return client.dumps({"success": False, "error": "; ".join(errors)})
    payload = {
        "status": status,
        "summary": summary,
        "tried": tried,
        "next_steps": next_steps,
        "blocker": blocker,
    }
    sent = await client.post("handoff", payload)
    if not sent.get("success"):
        return client.dumps(sent)
    report_state = get_global_report_state()
    if report_state is not None:
        report_state.update_scan_final_fields(
            executive_summary=f"Task {status}: {summary.strip()}",
            methodology="\n".join(f"- {t}" for t in tried) or "-",
            technical_analysis=(f"Blocker: {blocker.strip()}" if blocker else "-"),
            recommendations="\n".join(f"- {n}" for n in next_steps) or "-",
        )
    logger.info("finish_task: handoff written (%s)", status)
    return client.dumps(
        {
            "success": True,
            "scan_completed": True,
            "message": f"Handoff written ({status}). This worker stops now.",
        }
    )
