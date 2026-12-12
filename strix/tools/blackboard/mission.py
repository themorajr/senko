"""Senko mission mode: one Strix session, Main -> one Planner -> a few workers.

With ``SENKO_MISSION=1`` a Senko run is one long Strix session whose agent tree is
fixed (STEP 7B-2):

* the root agent is **Main**: it takes the operator's instructions (Thunderline),
  owns the mission and its hard calls, hands the work to the Planner and writes the
  final report with ``finish_scan``. It does no hands-on testing.
* Main spawns exactly one **Planner** at a time. The Planner plans, spawns the
  workers, reads their reports and keeps going until the goal is met.
* The Planner runs at most ``SENKO_MISSION_WORKERS`` **workers** at once (default 3).
  Workers test hands-on in the shared sandbox, can message each other, and cannot
  spawn agents.
* When the Planner's context fills up (Strix compacts it), it is told to hand over:
  ``handover_planner`` keeps its memo, it reports to Main and stays in the agent graph
  for review; Main spawns the next Planner, which starts from that memo.

``MissionPolicy`` enforces this at ``create_agent`` (runner hook ``agent_policy``),
picks each agent's tools by role (``select_tools``) and nudges a Planner whose
context was compacted (``on_compacted``). Facts, leads and search go to the run's
Blackboard through the same tools as worker mode.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from agents import RunContextWrapper, function_tool

from strix.core.hooks import ON_LLM_TURN_KEY, ON_TOOL_RESULT_KEY
from strix.tools.blackboard.client import post, worker_env
from strix.tools.blackboard.evidence import MISSING_PROOF, TrafficRef
from strix.tools.blackboard.hypotheses import (
    HYPOTHESIS_RULES,
    HYPOTHESIS_TOOL_NAMES,
    hypothesis_tools,
)
from strix.tools.blackboard.pool import (
    POOL_PLANNER_RULES,
    POOL_TOOL_NAMES,
    POOL_WORKER_RULES,
    make_dispatcher,
    pool_enabled,
    pool_tools,
)


if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from agents import Tool


logger = logging.getLogger(__name__)

MISSION_ENV = "SENKO_MISSION"
WORKERS_ENV = "SENKO_MISSION_WORKERS"
CHARTER_ENV = "SENKO_MISSION_CHARTER_FILE"
DEFAULT_WORKERS = 3
PLANNER_NAME = "Planner"
VERIFIER_NAME = "Verifier"
MAX_VERIFIERS = 1  # running at once; they do not take worker slots
BRIEF_DIR_ENV = "SENKO_SENTINEL_BRIEFS"  # operator-requested Sentinel briefs (v0.9.0c)
FINDING_ID = re.compile(r"\bfnd_[0-9a-f]{6,32}\b")
STEER_DELAY_S = 2.0
MEMO_FILE = "mission_memo.md"  # in the engine's working directory
_TERMINAL = frozenset({"completed", "stopped", "crashed", "failed"})

# Main coordinates; these are the only tools it keeps (no sandbox, browser or proxy).
MAIN_TOOLS = frozenset(
    {
        "create_agent",
        "send_message_to_agent",
        "wait_for_agents",
        "view_agent_graph",
        "stop_agent",
        "finish_scan",
        "think",
        "reply_to_operator",
        "request_operator_input",
        "record_facts",
        "record_lead",
        "search_blackboard",
        "get_threat_model",
        "list_notes",
        "get_note",
        "create_note",
        "update_note",
        "list_todos",
        "create_todo",
        "update_todo",
        "mark_todo_done",
        "list_coverage",
        "list_reports",
        "get_report",
        "list_tools",
        "view_tool",
    }
)
WORKER_DROPPED = frozenset(
    {
        "create_agent",
        "stop_agent",
        "handover_planner",
        "verify_finding",
        *POOL_TOOL_NAMES,
        *HYPOTHESIS_TOOL_NAMES,
    }
)
VERIFIER_DROPPED = frozenset(
    {"create_agent", "stop_agent", "handover_planner", *POOL_TOOL_NAMES, *HYPOTHESIS_TOOL_NAMES}
)

MAIN_RULES = """\
# Senko mission mode: you are MAIN

You lead this penetration test. You do not test anything yourself: you have no
sandbox, browser or proxy tools. Your team is one Planner, which runs the workers.

- First read the task and the operator's notes. They are orders: stop conditions
  ("stop after one finding") and exclusions ("no XSS") bind the whole team.
- Spawn exactly ONE agent, the Planner, with create_agent. Give it the goal, the
  scope, every operator order and what success looks like. Only one Planner may run at
  a time; to change its course, send_message_to_agent.
- The operator talks to you (Thunderline). Answer with reply_to_operator and pass
  orders on to the Planner at once with send_message_to_agent.
- Decide the hard calls the Planner brings you: scope questions, risky actions,
  whether to go deeper or stop. Stop the mission when a stop condition is met (tell the
  Planner to stop its workers, or stop_agent).
- If the Planner reports a HANDOVER (its context filled up), spawn a new Planner at
  once with the same goal; it receives the handover memo automatically.
- Findings are only final once a Verifier confirmed them. When you are told a new
  finding was filed, spawn a Verifier with create_agent: name it "Verifier ..." (one
  at a time), give it the report id, title, endpoint and how the worker found it. It
  reproduces the finding independently with a Safe PoC and records the verdict
  (verified / false positive / inconclusive). Stop conditions such as "stop after one
  finding" count verified findings.
- The operator may also ask you, even after the mission ended, to verify Grid findings
  (fnd_...): spawn one Verifier per finding, one at a time, and name the Grid finding
  id in its task; Senko attaches the brief. Do only that, then finish_scan again.
- Use wait_for_agents while the team works. Before you end the mission, call
  list_coverage: every surface the team tested must be in the coverage ledger (workers
  record it with record_coverage). If surfaces the team tested are missing, or rows are
  still needs_follow_up, tell the Planner to have them recorded or followed up first.
- When the Planner reports the mission done (or the budget runs out), write the final
  report with finish_scan: what was tested, every proved finding, what was not covered.
- The team keeps a shared tool library (list_tools): scripts saved by workers in this
  and earlier missions. Mention tools that were saved or adapted in the final report in
  one line; do not manage the library yourself.
- The operator sees the team under these names: Nexus (you), Cortex (the Planner),
  Strikers (the workers), Sentinel (the Verifier), the Grid (the shared blackboard) and
  Relays (a worker's hand-back of its results). Use them in replies to the operator and
  in the final report. Tool calls keep the internal names (name a new Planner
  "Planner ...", a new Verifier "Verifier ...").
"""

CORTEX_SPAWNING = """\
- Split the work into focused tasks and spawn workers for them with create_agent (at
  most {workers} running at once; when all slots are busy, wait_for_agents for one to
  report). Recon/mapping first, then the strongest leads. Workers cannot spawn agents.
"""
POOL_SPAWNING = """\
- Split the work into focused tasks and QUEUE them with queue_tasks (see "Striker
  pool" below); Senko starts the workers. Recon/mapping first, then the strongest
  leads. You cannot spawn workers yourself.
"""

PLANNER_RULES = """\
# Senko mission mode: you are the PLANNER

Main leads the mission and gave you the task below. You plan and run the work through
workers; you are the only Planner.

{spawning}{hypotheses}- Tell each worker exactly what is already known (facts, findings,
  accounts, what other workers cover) so it builds on the team's work instead of repeating it.
  search_blackboard and view_agent_graph show what the team has.
- Read every worker report, then decide: continue a partial task with a new worker,
  follow up strong leads, drop duplicates. Keep a short todo list.
- Coverage: tell every worker to record each surface it tests with record_coverage.
  Check list_coverage before you finish; assign follow-up for needs_follow_up rows
  (the worker moves the row with update_coverage), and record coverage yourself for
  anything you reviewed.
- Tool library: list_tools shows scripts the team saved (also from earlier missions
  and other targets). When one clearly fits a task, name it in the worker's task
  ("run_tool idor_id_walker on /api/orders/{{id}}"). Note useful tools in your memo.
- Follow Main's and the operator's orders first, including stop conditions and
  exclusions. Bring hard calls to Main with send_message_to_agent.
- When the goal is met or nothing worth testing is left, stop your workers and report
  to Main with agent_finish.
- If you are told your context filled up, call handover_planner with a complete memo
  (strategy, what is done, what each running worker does, what is next), then
  agent_finish. Main starts the next Planner from your memo.
"""

WORKER_RULES = """\
# Senko mission mode: you are a WORKER

The Planner gave you one focused task. Do it hands-on with your tools.
- You cannot spawn agents. Message another worker or the Planner with
  send_message_to_agent when you have something they need.
- Record facts for the team with record_facts as soon as you confirm them, and
  suspected issues you will not prove with record_lead. File proved issues with the
  vulnerability report tool (Safe PoC only).
- EVIDENCE: before you file, try to prove yourself wrong: compare a normal request
  (baseline) with your proof request, rule out caching, a shared error page or your own
  session doing the work, and write what you found in counterevidence. Pass the proxy
  request ids of the proof in http_exchange_ids, then attach_evidence with the baseline
  request (role baseline). Senko keeps snapshots of them for the report.
- COVERAGE is required: for every surface you test (endpoint, parameter, form,
  cookie, header) call record_coverage with the surface, the risk you tested for and
  the outcome, also when it came back clean (no_issue_found, ruled_out,
  not_applicable) and needs_follow_up for anything left open. If a row for that surface
  and risk already exists, move it with update_coverage instead. The operator's
  Coverage tab and the final report are built from these rows only; record_facts does
  not count as coverage.
- Use search_blackboard before repeating work another agent did.
- TOOL LIBRARY (optional, a time saver, never a detour):
  * Before writing a non-trivial script, list_tools once with a few keywords. Use a
    tool only if it clearly fits your task; otherwise write your own at once.
  * run_tool runs it in your sandbox. If it fails here, you may adapt it (view_tool,
    edit, save_tool) at most twice; after that, stop fixing it and write what you need.
  * When a script of yours worked and would help again (fuzzer, login/session helper,
    token forger, parser, PoC builder), save it once with save_tool: target URL,
    parameters, cookies and credentials as arguments, never hard-coded. A fix to the
    same tool keeps its name; a site-specific variant gets a new name with based_on.
    Do not save one-off commands.
- Follow the orders in the charter, including exclusions and stop conditions.
- Before agent_finish, check that every surface you tested is in the coverage ledger.
  Finish with agent_finish: what you did, what you found, what is left, and the
  library tools you used, saved or adapted (one line, names only).
"""

VERIFIER_RULES = """\
# Senko mission mode: you are the VERIFIER

Main asked you to check ONE finding: a filed report, or a Grid finding the operator
picked (then a brief below says what the original Striker did). You did not find it;
do not trust it. Reproduce it yourself, independently, hands-on with your tools:
- Use a Safe PoC only: the smallest harmless request that proves the issue (read a
  version string, reflect a marker, compare two responses). No data changes, no
  destructive payloads, no denial of service, no access to other users' real data.
- Decide: verified (you reproduced it and saw the impact), false_positive (it does not
  reproduce and you understand why the report was wrong) or inconclusive (blocked,
  e.g. login needed, WAF, rate limit).
- If it was only SUSPECTED (never filed) and you verify it, file it first with the
  vulnerability report tool (your Safe PoC). Never file a finding that was filed.
- Call verify_finding exactly once with the report id and/or the Grid finding id
  (fnd_...) you were given, your verdict and the evidence (requests and responses,
  trimmed). For a verified verdict also pass traffic_refs: the proxy request id of
  your reproduction (role verification) and of a normal request to compare
  (role baseline); Senko keeps them as the finding's proof. If the finding's surface
  has a coverage row, move it with update_coverage when your verdict changes its
  outcome (false_positive -> no_issue_found). Then agent_finish with a one-line summary.
- A library tool (list_tools) may help you reproduce, but read it first (view_tool):
  your check must stay independent and safe.
- You cannot spawn agents. Stay on this one finding.
"""

HANDOVER_NUDGE = (
    "Your context window filled up and was just compacted. Hand over now: call "
    "handover_planner with a complete memo (strategy, done, what each running worker is "
    "doing, next steps), then agent_finish with a one-line summary. Main will start the "
    "next Planner from your memo."
)

_ROLE: contextvars.ContextVar[str | None] = contextvars.ContextVar("senko_role", default=None)
_POLICY: MissionPolicy | None = None


def mission_enabled() -> bool:
    return os.environ.get(MISSION_ENV, "").strip() in ("1", "true", "yes")


def _workers() -> int:
    try:
        return max(1, min(int(os.environ.get(WORKERS_ENV) or DEFAULT_WORKERS), 8))
    except ValueError:
        return DEFAULT_WORKERS


def _charter() -> str:
    path = os.environ.get(CHARTER_ENV, "").strip()
    if not path:
        return ""
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        logger.warning("mission charter %s is unreadable", path)
        return ""


def sentinel_brief(task: str) -> str:
    """The brief Senko wrote for a Grid finding named in a Verifier's task (v0.9.0c).

    The operator sends Sentinels into a mission run from the Grid or Findings tab;
    Senko writes ``<SENKO_SENTINEL_BRIEFS>/<finding id>.md`` (what the original
    Striker did, facts, traffic) so Main only has to name the finding id.
    """
    folder = os.environ.get(BRIEF_DIR_ENV, "").strip()
    if not folder:
        return ""
    for finding_id in dict.fromkeys(FINDING_ID.findall(task)):
        with contextlib.suppress(OSError):
            text = (Path(folder) / f"{finding_id}.md").read_text(encoding="utf-8").strip()
            if text:
                return text
    return ""


def role_for_name(name: str) -> str:
    if name.startswith(PLANNER_NAME):
        return "planner"
    if name.startswith(VERIFIER_NAME):
        return "verifier"
    return "worker"


class MissionPolicy:
    """The fixed Main -> Planner -> workers tree of one mission session."""

    def __init__(self, *, workers: int, charter: str) -> None:
        self.workers = workers
        self.charter = charter
        self.memo: str | None = None
        self.planners = 0
        self.nudged: set[str] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        # v0.9.0d Striker pool: Cortex queues tasks, the dispatcher spawns Strikers.
        self.pool = make_dispatcher(self, workers)

    # -- Striker pool --------------------------------------------------------------

    def attach(self, root_ctx: dict[str, Any]) -> None:
        """Runner hook: the session's root context exists (start the dispatcher)."""
        if self.pool is None:
            return
        root_ctx[ON_LLM_TURN_KEY] = self.pool.on_llm_turn
        root_ctx[ON_TOOL_RESULT_KEY] = self.pool.on_tool_result
        self.pool.attach(root_ctx)

    def close(self) -> None:
        if self.pool is not None:
            self.pool.close()

    # -- roles and tools ------------------------------------------------------

    def select_tools(
        self, *, is_root: bool, skills: list[str], tools: Sequence[Tool]
    ) -> list[Tool]:
        del skills
        role = "main" if is_root else (_ROLE.get() or "worker")
        names = [getattr(t, "name", "") for t in tools]
        if role == "main":
            return [t for t, n in zip(tools, names, strict=True) if n in MAIN_TOOLS]
        if role == "worker":
            return [t for t, n in zip(tools, names, strict=True) if n not in WORKER_DROPPED]
        if role == "verifier":
            return [t for t, n in zip(tools, names, strict=True) if n not in VERIFIER_DROPPED]
        # The Planner: in pool mode it queues instead of spawning.
        dropped = {"verify_finding", "create_agent"} if self.pool else {"verify_finding"}
        if self.pool is None:
            dropped |= POOL_TOOL_NAMES
        return [t for t, n in zip(tools, names, strict=True) if n not in dropped]

    def wrap_factory(self, factory: Callable[..., Any]) -> Callable[..., Any]:
        """Build each child with its role set, so ``select_tools`` can see it."""

        def build(*, name: str, skills: list[str]) -> Any:
            token = _ROLE.set(role_for_name(name))
            try:
                return factory(name=name, skills=skills)
            finally:
                _ROLE.reset(token)

        return build

    # -- spawning -----------------------------------------------------------------

    @staticmethod
    def _role_of(coordinator: Any, agent_id: str) -> str:
        if coordinator.parent_of.get(agent_id) is None:
            return "main"
        return role_for_name(str(coordinator.names.get(agent_id) or ""))

    def _active(self, coordinator: Any, role: str) -> list[str]:
        return [
            aid
            for aid, parent in coordinator.parent_of.items()
            if parent is not None
            and self._role_of(coordinator, aid) == role
            and coordinator.statuses.get(aid) not in _TERMINAL
        ]

    def _orders(self) -> str:
        return f"## Mission charter and orders\n{self.charter}\n\n" if self.charter else ""

    async def before_spawn(self, kwargs: dict[str, Any]) -> dict[str, Any] | None:  # noqa: PLR0911, PLR0912
        """Check and shape a ``create_agent`` call; returns an error result to refuse it."""
        parent_ctx = kwargs.get("parent_ctx") or {}
        coordinator = parent_ctx.get("coordinator")
        parent_id = parent_ctx.get("agent_id")
        if coordinator is None or not isinstance(parent_id, str):
            return None
        async with coordinator._lock:  # read a consistent tree
            parent_role = self._role_of(coordinator, parent_id)
            planners = self._active(coordinator, "planner")
            workers = self._active(coordinator, "worker")
            verifiers = self._active(coordinator, "verifier")
        task = str(kwargs.get("task") or "")
        name = str(kwargs.get("name") or "")
        pool_task = kwargs.pop("pool_task", None)  # set only by the Striker pool dispatcher
        if isinstance(pool_task, dict):
            if len(workers) >= self.workers:
                return _refuse(f"all {self.workers} worker slots are busy")
            rules = POOL_WORKER_RULES.format(
                turns=pool_task.get("turns"), minutes=pool_task.get("minutes")
            )
            kwargs["task"] = f"{WORKER_RULES}\n{rules}\n{self._orders()}## Your Grid task\n{task}"
            return None
        if name.startswith(VERIFIER_NAME) or parent_role == "verifier":
            return self._spawn_verifier(kwargs, parent_role, verifiers, task)
        if parent_role == "worker":
            return _refuse(
                "Workers cannot spawn agents. Tell the Planner what needs doing with "
                "send_message_to_agent or in your agent_finish report."
            )
        if parent_role == "main":
            if planners:
                return _refuse(
                    f"A Planner is already running ({planners[0]}); only one at a time. "
                    "Send it your orders with send_message_to_agent."
                )
            # After a resume the tree already holds the earlier Planners.
            existing = sum(1 for n in coordinator.names.values() if str(n).startswith(PLANNER_NAME))
            self.planners = max(self.planners, existing) + 1
            number = self.planners
            kwargs["name"] = PLANNER_NAME if number == 1 else f"{PLANNER_NAME} {number}"
            handover = ""
            if self.memo:
                handover = f"## Handover memo from the previous Planner\n{self.memo}\n\n"
            if self.pool is not None:
                spawning = POOL_SPAWNING
                pool_rules = POOL_PLANNER_RULES.format(
                    workers=self.workers, turns=self.pool.turns, minutes=self.pool.minutes
                )
            else:
                spawning = CORTEX_SPAWNING.format(workers=self.workers)
                pool_rules = ""
            kwargs["task"] = (
                PLANNER_RULES.format(spawning=spawning, hypotheses=HYPOTHESIS_RULES)
                + (f"\n{pool_rules}" if pool_rules else "")
                + "\n"
                + self._orders()
                + handover
                + f"## Task from Main\n{task}"
            )
            return None
        if self.pool is not None and parent_role == "planner":
            return _refuse(
                "Striker pool: you do not spawn workers. Queue the task with queue_tasks; "
                "Senko starts a worker as soon as a slot is free."
            )
        if len(workers) >= self.workers:
            return _refuse(
                f"{len(workers)} workers are already running (the limit is {self.workers}). "
                "Use wait_for_agents for one to report, then spawn the next."
            )
        name = str(kwargs.get("name") or "Worker")
        if name.startswith(PLANNER_NAME):
            kwargs["name"] = f"Worker {name}"
        kwargs["task"] = f"{WORKER_RULES}\n{self._orders()}## Your task\n{task}"
        return None

    def _spawn_verifier(
        self, kwargs: dict[str, Any], parent_role: str, verifiers: list[str], task: str
    ) -> dict[str, Any] | None:
        if parent_role != "main":
            return _refuse(
                "Only Main starts a Verifier. Report the finding (vulnerability report "
                "tool); Senko tells Main, which sends a Verifier."
            )
        if len(verifiers) >= MAX_VERIFIERS:
            return _refuse(
                f"A Verifier is already running ({verifiers[0]}); one at a time. Use "
                "wait_for_agents, then send the next finding to a new Verifier."
            )
        brief = sentinel_brief(task)
        kwargs["task"] = f"{VERIFIER_RULES}\n{self._orders()}## Main's task\n{task}\n" + (
            f"\n{brief}" if brief else ""
        )
        return None

    # -- planner handover -----------------------------------------------------------

    async def on_compacted(self, context: dict[str, Any]) -> None:
        coordinator = context.get("coordinator")
        agent_id = context.get("agent_id")
        if coordinator is None or not isinstance(agent_id, str) or agent_id in self.nudged:
            return
        if self._role_of(coordinator, agent_id) != "planner":
            return
        self.nudged.add(agent_id)
        # The hook runs before the agent's next stream starts; steer a moment later so
        # the instruction interrupts that stream after its first turn.
        task = asyncio.create_task(_steer_later(coordinator, agent_id, HANDOVER_NUDGE))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)


async def _steer_later(coordinator: Any, agent_id: str, content: str) -> None:
    await asyncio.sleep(STEER_DELAY_S)
    if not await coordinator.steer(agent_id, content):
        logger.info("handover nudge for %s not delivered (agent finished)", agent_id)


def _refuse(error: str) -> dict[str, Any]:
    return {"success": False, "error": error, "agent_id": None}


@function_tool(timeout=30)
async def handover_planner(ctx: RunContextWrapper, memo: str) -> str:
    """Planner only: hand the mission over to the next Planner.

    Call this when told your context filled up. Write a complete memo: the strategy,
    what is done and found, what each running worker is doing, and the next steps.
    Then call agent_finish. Main starts the next Planner, which receives this memo.

    Args:
        memo: Everything the next Planner needs to continue without you.
    """
    del ctx
    text = memo.strip()
    if not text:
        return json.dumps({"success": False, "error": "write the memo"})
    if _POLICY is not None:
        _POLICY.memo = text
    with contextlib.suppress(OSError):  # survives a pause/resume of the session
        Path(MEMO_FILE).write_text(text, encoding="utf-8")
    if worker_env() is not None:
        await post(
            "facts",
            {"facts": [{"kind": "note", "value": "Planner handover memo", "detail": text[:4000]}]},
        )
    return json.dumps(
        {
            "success": True,
            "note": "Memo saved. Now call agent_finish with a one-line summary that says "
            "HANDOVER; Main starts the next Planner from your memo.",
        }
    )


@function_tool(timeout=60)
async def verify_finding(
    ctx: RunContextWrapper,
    verdict: Literal["verified", "false_positive", "inconclusive"],
    evidence: str,
    report_id: str = "",
    finding_id: str = "",
    traffic_refs: list[TrafficRef] | None = None,
) -> str:
    """Verifier only: record your verdict on ONE finding.

    Args:
        verdict: verified (reproduced, impact seen), false_positive (does not
            reproduce, the report was wrong) or inconclusive (could not test).
        evidence: The Safe PoC requests and responses (trimmed) or why it failed.
        report_id: The filed report's id (e.g. "vuln-0001"), also the one you filed
            for a suspected finding you verified.
        finding_id: The Grid finding id (e.g. "fnd_1a2b3c") when Main gave you one.
        traffic_refs: The proxy request ids of your reproduction (role verification)
            and a baseline (role baseline). Required for a verified verdict; Senko keeps
            snapshots of them as the finding's evidence.
    """
    del ctx
    if not (report_id.strip() or finding_id.strip()) or not evidence.strip():
        return json.dumps(
            {"success": False, "error": "give the report id or Grid finding id, and the evidence"}
        )
    if verdict == "verified" and not traffic_refs:
        return json.dumps({"success": False, "error": MISSING_PROOF})
    if worker_env() is None:
        return json.dumps({"success": False, "error": "no Blackboard in this run"})
    payload = {
        "report_id": report_id.strip(),
        "finding_id": finding_id.strip(),
        "verdict": verdict,
        "evidence": evidence[:8000],
    }
    return json.dumps(await post("verify", payload))


def mission_scan_kwargs() -> dict[str, Any] | None:
    """Extra ``run_strix_scan`` arguments for a mission run, or None."""
    global _POLICY  # noqa: PLW0603  # one policy per engine process
    if not mission_enabled():
        return None
    _POLICY = MissionPolicy(workers=_workers(), charter=_charter())
    with contextlib.suppress(OSError):
        _POLICY.memo = Path(MEMO_FILE).read_text(encoding="utf-8").strip() or None
    return {
        "root_instructions_override": MAIN_RULES,
        "select_tools": _POLICY.select_tools,
        "agent_policy": _POLICY,
    }


def mission_tools() -> tuple[Tool, ...]:
    return (
        handover_planner,
        verify_finding,
        *hypothesis_tools(),
        *(pool_tools() if pool_enabled() else ()),
    )


__all__ = [
    "MAIN_RULES",
    "MissionPolicy",
    "handover_planner",
    "mission_enabled",
    "mission_scan_kwargs",
    "mission_tools",
    "verify_finding",
]
