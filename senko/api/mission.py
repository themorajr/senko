"""Blackboard mode: run a target as tasks on a shared board, one Strix worker per task.

A blackboard run ("mission") never starts one big engine process. Instead:

1. ``start`` writes Main's charter and wakes the Planner, which seeds the board.
2. ``tick`` (every poll, from ``app.sync_runs``) watches the workers: findings a
   worker files reach the board and the run's findings cache while it works; when
   a worker ends, its logs are indexed as artifacts and a handoff is made if the
   worker left none.
3. New handoffs and answered decisions wake the Planner (a fresh LLM session that
   reads the board, ``brain.py``). It adds tasks with prerequisites, cancels stale
   ones and may escalate a fork to Main.
4. Ready tasks (prerequisites met) start as workers, up to ``max_workers`` at once,
   while the turn and USD budgets last.
5. Main checks in at checkpoints: forks, Critical findings, budget steps, and when
   the turn budget runs out with work left it asks the operator (Thunderline popup)
   whether to extend. When nothing is left, Main writes ``report.md``.

Brain calls (Planner / Main) run in a small thread pool so the poll loop never
waits on an LLM; only the call itself runs there, every board read and write
happens in the poll loop. ``SENKO_PLANNER=rules`` keeps STEP 7A's fixed rules
(no LLM calls at all).

Each worker is an ordinary engine run in ``<data>/runs/<run>/workers/<task>/``,
started by the same launcher as classic runs, with the Blackboard environment
(``strix/tools/blackboard``) that switches the engine to worker mode.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from typing import TYPE_CHECKING, Any, Protocol

from senko.api.board import ROLES, VERDICTS, Board, norm_severity, vuln_class
from senko.api.brain import (
    MAX_PENDING,
    Brain,
    MissionView,
    Plan,
    llm_completion,
    plain_report,
    use_llm,
)
from senko.api.db import compact_findings, now
from senko.api.levels import RUN_LEVELS, max_turns_for
from senko.api.runs import build_run_spec, find_run_dir, log_tail
from strix.interface.viewer.transcript import (
    build_run_state,
    read_run_summary,
    read_vulnerabilities,
)
from strix.tools.blackboard.client import (
    TASK_FILE_ENV,
    TOKEN_ENV,
    URL_ENV,
    spool_dir,
)
from strix.tools.blackboard.mission import (
    CHARTER_ENV as MISSION_CHARTER_ENV,
)
from strix.tools.blackboard.mission import (
    DEFAULT_WORKERS as DEFAULT_MISSION_WORKERS,
)
from strix.tools.blackboard.mission import (
    MISSION_ENV,
)
from strix.tools.blackboard.mission import (
    WORKERS_ENV as MISSION_WORKERS_ENV,
)
from strix.tools.blackboard.pool import MINUTES_ENV as STRIKER_MINUTES_ENV
from strix.tools.blackboard.pool import SPAWN_MODE_ENV
from strix.tools.blackboard.pool import TURNS_ENV as STRIKER_TURNS_ENV


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from senko.api.db import Store
    from senko.api.runs import Launcher, RunSpec


logger = logging.getLogger(__name__)

INTERNAL_URL_ENV = "SENKO_INTERNAL_URL"
WORKERS_ENV = "SENKO_MAX_WORKERS"
DEFAULT_INTERNAL_URL = "http://127.0.0.1:8080"
WORKERS_DIR = "workers"
# "mission" (STEP 7B-2): one Strix session, Main -> one Planner -> a few workers.
MODES = ("mission", "strix", "blackboard")
# STEP 7D: blackboard mode is retired for new runs (old runs stay viewable).
# SENKO_LEGACY_BLACKBOARD=1 still allows it, for tests and comparisons.
NEW_RUN_MODES = ("mission", "strix")
LEGACY_BLACKBOARD_ENV = "SENKO_LEGACY_BLACKBOARD"
SESSION_TITLE = "Mission session (Nexus -> Cortex -> Strikers)"
CHARTER_FILE = "charter.md"

# Budgets (defaults; Main can extend the turn budget with the operator's OK).
TASK_TURNS = 60  # turn budget of one worker
MISSION_TURN_FACTOR = 4  # a mission may use run-level turns x this across all workers
MAX_TASKS = 40  # tasks per mission, whatever the budget
MAX_CHAIN = 3  # a partial task continued at most this many times in a row
MAX_FOLLOW_UPS = 4  # next-step suggestions turned into tasks per handoff
TRANSCRIPT_CHARS = 400_000
DECISION_SECONDS = 600  # how long the operator has to answer Main's question
BUDGET_STEPS = (25, 50, 75)  # % of the turn budget at which Main logs a checkpoint
EXTEND_OPTION = "Extend by {turns} turns"
FINISH_OPTION = "Finish now and write the report"
REPORT_FILE = "report.md"
STOPPED_NOTE = "the planner stopped it"
NOTED_REPLY = "Noted. Your instruction is on the board for the Planner and every worker."


def internal_url() -> str:
    return (os.environ.get(INTERNAL_URL_ENV) or DEFAULT_INTERNAL_URL).rstrip("/")


def max_workers() -> int:
    try:
        return max(1, min(int(os.environ.get(WORKERS_ENV, "1")), 8))
    except ValueError:
        return 1


def mission_turns(run_level: str) -> int:
    """Turn budget of a whole mission (all workers together); 0 = unlimited."""
    if run_level not in RUN_LEVELS:
        return 0
    return max_turns_for(run_level) * MISSION_TURN_FACTOR


def _clip(text: Any, limit: int) -> str:
    value = str(text or "").strip()
    return value if len(value) <= limit else value[: limit - 1] + "…"


# -- planner ---------------------------------------------------------------------


@dataclass
class PlannedTask:
    title: str
    objective: str
    role: str = "general"
    prerequisites: tuple[str, ...] = ()
    priority: int = 50
    parent_id: str | None = None
    from_handoff_id: str | None = None
    turns: int = TASK_TURNS


class Planner(Protocol):
    def seed(self, run: dict[str, Any], target: dict[str, Any]) -> list[PlannedTask]: ...

    def on_handoff(
        self, run: dict[str, Any], task: dict[str, Any], handoff: dict[str, Any], board: Board
    ) -> list[PlannedTask]: ...


_ROLE_WORDS = (
    ("verify", ("verify", "confirm", "re-test", "retest", "validate")),
    ("exploit", ("exploit", "escalat", "pivot", "chain", "extract", "dump")),
    ("vuln", ("inject", "sqli", "xss", "idor", "ssrf", "csrf", "traversal", "test ", "fuzz")),
    ("mapping", ("crawl", "map ", "enumerat", "spider", "discover", "endpoint")),
    ("recon", ("recon", "fingerprint", "port", "subdomain", "technolog")),
)


def guess_role(text: str) -> str:
    lower = f" {text.lower()} "
    for role, words in _ROLE_WORDS:
        if any(w in lower for w in words):
            return role
    return "general"


def _norm_title(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


class RulePlanner:
    """STEP 7A's planner: fixed rules, no LLM. STEP 7B replaces it."""

    def seed(self, run: dict[str, Any], target: dict[str, Any]) -> list[PlannedTask]:
        del run
        goal = str(target.get("goal") or "").strip()
        if target.get("whitebox") and not target.get("scope"):
            objective = (
                "Map the source code: structure, entry points, routes and their handlers, "
                "authentication and authorization logic, data flows to dangerous sinks, and "
                "dependencies. Record each as a fact. Note suspected issues as leads."
            )
            title = "Map the code base"
        else:
            objective = (
                "Recon and map the attack surface of the in-scope targets: technologies and "
                "versions, pages and API endpoints with their parameters, forms, how login and "
                "sessions work, interesting files. Record each as a fact. Note suspected "
                "vulnerabilities as leads; prove and report only what is quick and clear."
            )
            title = "Recon and map the attack surface"
        if goal:
            objective += f" Keep the mission goal in mind: {goal}"
        return [PlannedTask(title=title, objective=objective, role="recon", priority=90)]

    def on_handoff(
        self, run: dict[str, Any], task: dict[str, Any], handoff: dict[str, Any], board: Board
    ) -> list[PlannedTask]:
        del run
        if handoff["status"] == "blocked":
            return []  # 7B: the planner escalates to Main / the operator instead
        out: list[PlannedTask] = []
        existing = {_norm_title(t["title"]) for t in board.tasks(task["run_id"])}
        if handoff["status"] == "partial" and _chain_length(board, task) < MAX_CHAIN:
            base = re.sub(r"\s*\(cont\. \d+\)$", "", task["title"])
            out.append(
                PlannedTask(
                    title=f"{base} (cont. {_chain_length(board, task) + 1})",
                    objective=task["objective"],
                    role=task["role"],
                    priority=int(task["priority"]),
                    parent_id=task["id"],
                    from_handoff_id=handoff["id"],
                )
            )
        for step in handoff["next_steps"][:MAX_FOLLOW_UPS]:
            title = _clip(step, 160)
            if _norm_title(title) in existing:
                continue
            existing.add(_norm_title(title))
            out.append(
                PlannedTask(
                    title=title,
                    objective=(
                        f"{step}\n\nSuggested by the worker of '{task['title']}'; "
                        "its handoff is below."
                    ),
                    role=guess_role(step),
                    prerequisites=(task["id"],),
                    priority=40,
                    parent_id=task["id"],
                    from_handoff_id=handoff["id"],
                )
            )
        return out


def _chain_length(board: Board, task: dict[str, Any]) -> int:
    """How many continuations of the same task came before ``task``."""
    length = 0
    current = task
    while current.get("parent_id") and "(cont." in str(current["title"]):
        parent = board.get_task(current["parent_id"])
        if parent is None:
            break
        length += 1
        current = parent
    return length


# -- task brief and worker run ------------------------------------------------------


def task_brief(board: Board, run: dict[str, Any], task: dict[str, Any]) -> str:  # noqa: PLR0912
    """The Markdown a worker gets as its task (rules come from the engine)."""
    lines = [
        "## Your task",
        f"Task {task['id']} — role: {task['role']}",
        f"Title: {task['title']}",
        "",
        "Objective:",
        str(task["objective"]).strip(),
        "",
        f"Turn budget for this task: {task['turn_budget']} turns.",
    ]
    if task.get("from_handoff_id"):
        handoff = board.get_handoff(task["from_handoff_id"])
        if handoff is not None:
            lines += ["", "## Where the previous worker left off", f"Status: {handoff['status']}"]
            lines += ["Summary:", handoff["summary"]]
            if handoff["tried"]:
                lines += ["Tried:", *[f"- {t}" for t in handoff["tried"]]]
            if handoff["next_steps"]:
                lines += ["Its suggested next steps:", *[f"- {n}" for n in handoff["next_steps"]]]
            if handoff.get("blocker"):
                lines += [f"Blocker: {handoff['blocker']}"]
            if handoff["artifact_ids"]:
                lines += [
                    "Its raw logs are searchable with search_blackboard (artifacts "
                    + ", ".join(handoff["artifact_ids"])
                    + ")."
                ]
    skip = task.get("from_handoff_id")
    prereqs: list[dict[str, Any]] = []
    for pre in task.get("prerequisites") or []:
        found = board.handoff_for(pre)
        if found is not None and found["id"] != skip:
            prereqs.append(found)
    if prereqs:
        lines += ["", "## Work this task builds on (handoffs of its prerequisites)"]
        for handoff in prereqs:
            summary = _clip(handoff["summary"], 1200)
            lines.append(f"- {handoff['task_id']} ({handoff['status']}): {summary}")
            lines += [f"    next: {n}" for n in handoff["next_steps"][:5]]
    seen = {h["id"] for h in prereqs} | {skip}
    others = [
        h for h in board.handoffs(run["id"]) if h["task_id"] != task["id"] and h["id"] not in seen
    ][-4:]
    if others:
        lines += ["", "## Latest handoffs from other workers"]
        lines += [f"- {h['task_id']} ({h['status']}): {_clip(h['summary'], 400)}" for h in others]
    guidance = main_guidance(board, run["id"])
    if guidance:
        lines += [
            "",
            "## Orders from Main and the operator (follow them)",
            *[f"- {g}" for g in guidance],
        ]
    lines += [
        "",
        "Other workers read the Blackboard while you work: record what they need as facts "
        "as soon as you learn it (kind 'note' for anything that is not an endpoint, "
        "credential, tech or parameter), and use search_blackboard before repeating work.",
    ]
    brief = board.brief(run["id"])
    if brief:
        lines += ["", "## The Blackboard so far", brief]
    return "\n".join(lines) + "\n"


def main_guidance(board: Board, run_id: str, limit: int = 10) -> list[str]:
    """Standing orders for the Planner and workers: Main's directives and the operator's
    Thunderline instructions (newest last)."""
    out: list[str] = []
    for e in board.events(run_id):
        if not e["summary"]:
            continue
        if e["actor"] == "main" and e["kind"] in ("guidance", "decision", "directive"):
            out.append(f"Main: {e['summary']}")
        elif e["actor"] == "operator" and e["kind"] == "instruction":
            out.append(f"Operator: {e['summary']}")
    return out[-limit:]


def charter_text(target: dict[str, Any], run: dict[str, Any]) -> str:
    """Main's rules of engagement for a mission, from the target's settings."""
    lines = [f"Target: {target.get('name')}"]
    if target.get("scope"):
        lines.append(f"In scope: {' '.join(str(target['scope']).split())}")
    if target.get("exclude_list"):
        lines.append(f"Out of scope (never touch): {' '.join(str(target['exclude_list']).split())}")
    if target.get("whitebox"):
        lines.append("Source code of the target is available to the workers (whitebox).")
    lines.append(f"Run level: {target.get('run_level')} · model: {run.get('model')}")
    if str(target.get("goal") or "").strip():
        lines.append(f"Goal: {str(target['goal']).strip()}")
    if str(target.get("notes") or "").strip():
        lines += [
            "OPERATOR INSTRUCTIONS (follow these first; they override everything below,",
            "including stop conditions such as 'stop after one finding' and exclusions",
            "such as 'exclude XSS'):",
            str(target["notes"]).strip(),
        ]
    lines += [
        "Rules of engagement:",
        "- Test only what is in scope; leave out-of-scope hosts and paths alone.",
        "- No brute force or password spraying, no denial of service, no destructive or",
        "  data-changing actions beyond a minimal, reversible proof.",
        "- Prove issues with safe PoCs; stop at showing impact, do not exploit further.",
        "- Use the test credentials and login steps the target provides; do not create",
        "  or take over other users' accounts.",
    ]
    return "\n".join(lines)


@dataclass
class _Job:
    """A Planner / Main call running in the brain thread pool."""

    kind: str  # plan | fork | critical | extend | report
    future: Future[Any]
    meta: dict[str, Any] = field(default_factory=dict)


def _escalation(decision: dict[str, Any]) -> dict[str, Any]:
    return {
        "question": decision["question"],
        "options": decision["options"],
        "recommended": decision["default_option"],
    }


class Missions:
    """Runs blackboard-mode runs: seeds, dispatches and collects workers."""

    def __init__(
        self,
        store: Store,
        data: Path,
        launcher: Launcher,
        *,
        context: Callable[[dict[str, Any]], dict[str, Any] | None],
        planner: Planner | None = None,
        spec_extras: Callable[[RunSpec], None] | None = None,
        brain: Callable[[dict[str, Any]], Brain | None] | None = None,
    ) -> None:
        """``context(run)`` gives what a worker spec needs, read fresh from the store:
        ``target``, ``llm`` (profile), ``tenant``, ``auth`` (with secrets) and ``source``
        (whitebox folder or None); None when the run can no longer start workers.

        ``brain(run)`` gives the Planner/Main LLM of a run, or None for the fixed rules;
        by default an LLM on the run's own profile and model unless ``SENKO_PLANNER=rules``.
        ``planner`` is the rules planner used without an LLM (and when a call fails)."""
        self.store = store
        self.board = Board(store)
        self.data = data
        self.launcher = launcher
        self.context_for = context
        self.planner: Planner = planner or RulePlanner()
        # Adds the run-wide extras (skills env) to every worker spec.
        self.spec_extras = spec_extras
        self.brain_for = brain
        self._jobs: dict[str, _Job] = {}
        self._pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="senko-brain")

    # -- paths ----------------------------------------------------------------

    def run_workdir(self, run_id: str) -> Path:
        return self.data / "runs" / run_id

    def worker_workdir(self, run_id: str, task_id: str) -> Path:
        return self.run_workdir(run_id) / WORKERS_DIR / task_id

    def current_task(self, run_id: str) -> dict[str, Any] | None:
        """The task to show in live views: a running one, else the latest that ran."""
        tasks = [t for t in self.board.tasks(run_id) if t.get("started_at")]
        running = [t for t in tasks if t["status"] == "in_progress"]
        pool = running or tasks
        return max(pool, key=lambda t: str(t["started_at"])) if pool else None

    def run_dir(self, run_id: str) -> Path | None:
        task = self.current_task(run_id)
        if task is None:
            return None
        return find_run_dir(self.worker_workdir(run_id, task["id"]))

    def workdir(self, run_id: str) -> Path:
        task = self.current_task(run_id)
        return self.worker_workdir(run_id, task["id"]) if task else self.run_workdir(run_id)

    def worker_run_dir(self, run_id: str, task_id: str) -> Path | None:
        return find_run_dir(self.worker_workdir(run_id, task_id))

    # -- start / stop -------------------------------------------------------------

    def start(self, run: dict[str, Any], target: dict[str, Any]) -> dict[str, Any]:
        """Write Main's charter and wake the Planner; returns the updated run."""
        self.run_workdir(run["id"]).mkdir(parents=True, exist_ok=True)
        turns = mission_turns(target.get("run_level", ""))
        self.store.update_run(
            run["id"], handle="board", status="running", started_at=now(), board_turns=turns
        )
        current = self.store.get_run(run["id"]) or run
        budget = f"{turns} turns" if turns else "no turn limit"
        if float(current.get("budget_usd") or 0) > 0:
            budget += f", ${float(current['budget_usd']):.2f}"
        self.board.add_event(
            run["id"],
            actor="main",
            kind="charter",
            summary=f"Mission started ({budget}, up to {max_workers()} workers at once). "
            "Rules: in scope only, no brute force, no denial of service, safe PoCs only.",
            detail={"charter": charter_text(target, current), "turns": turns},
        )
        self._wake(current)
        self.dispatch(current)
        return current

    def stop(self, run: dict[str, Any]) -> None:
        for task in self.board.tasks(run["id"]):
            if task["status"] == "in_progress" and task.get("handle"):
                with contextlib.suppress(Exception):
                    self.launcher.stop(task["handle"])

    def _add(self, run: dict[str, Any], planned: PlannedTask, *, created_by: str) -> dict[str, Any]:
        return self.board.add_task(
            run["id"],
            title=planned.title,
            objective=planned.objective,
            role=planned.role,
            prerequisites=list(planned.prerequisites),
            priority=planned.priority,
            turn_budget=planned.turns,
            created_by=created_by,
            parent_id=planned.parent_id,
            from_handoff_id=planned.from_handoff_id,
        )

    def add_operator_task(self, run: dict[str, Any], planned: PlannedTask) -> dict[str, Any]:
        """A task the operator put on the board by hand (7A: the operator can plan too)."""
        return self._add(run, planned, created_by="operator")

    # -- budget ---------------------------------------------------------------------

    @staticmethod
    def turn_budget(run: dict[str, Any], target: dict[str, Any]) -> int:
        """The mission's turn budget: set at start, raised when Main extends it."""
        return int(run.get("board_turns") or 0) or mission_turns(target.get("run_level", ""))

    def turns_used(self, run_id: str) -> int:
        return sum(int(t["turns_used"] or 0) for t in self.board.tasks(run_id))

    def turns_left(self, run: dict[str, Any], target: dict[str, Any]) -> int | None:
        total = self.turn_budget(run, target)
        if not total:
            return None
        used = sum(int(t["turns_used"] or 0) for t in self.board.tasks(run["id"]))
        running = sum(
            int(t["turn_budget"])
            for t in self.board.tasks(run["id"])
            if t["status"] == "in_progress"
        )
        return max(total - used - running, 0)

    def usd_left(self, run: dict[str, Any]) -> float | None:
        budget = float(run.get("budget_usd") or 0)
        if budget <= 0:
            return None
        spent = sum(float(t["cost_usd"] or 0) for t in self.board.tasks(run["id"]))
        spent += self.board.brain_cost(run["id"])
        return max(budget - spent, 0.0)

    # -- workers ----------------------------------------------------------------------

    def _start_worker(self, run: dict[str, Any], task: dict[str, Any], turns: int) -> None:
        ctx = self.context_for(run)
        if ctx is None:
            self.board.update_task(task["id"], status="cancelled", note="the target is gone")
            return
        token = self.board.claim(task["id"])
        if token is None:
            return
        self.board.update_task(task["id"], turn_budget=turns)
        task = {**task, "turn_budget": turns}
        usd = self.usd_left(run)
        worker = {
            "id": task["id"],
            "max_turns": turns,
            "model": run["model"],
            "budget_usd": usd if usd is not None else 0,
        }
        workdir = self.worker_workdir(run["id"], task["id"])
        spec = build_run_spec(
            ctx["target"],
            worker,
            ctx["llm"],
            self.data,
            ctx["tenant"],
            auth=ctx["auth"],
            source_path=ctx["source"],
            workdir=workdir,
            worker=True,
        )
        spec.files["task.md"] = task_brief(self.board, run, task)
        spec.env.update(
            {
                URL_ENV: f"{internal_url()}/api/worker/{task['id']}",
                TOKEN_ENV: token,
                TASK_FILE_ENV: str(workdir / "task.md"),
            }
        )
        if self.spec_extras is not None:
            self.spec_extras(spec)
        try:
            handle = self.launcher.start(spec)
        except Exception as exc:
            logger.exception("worker for task %s could not start", task["id"])
            self.board.update_task(task["id"], status="blocked", ended_at=now(), token=None)
            self.board.write_handoff(
                task,
                status="blocked",
                summary="The worker could not start.",
                blocker=str(exc),
                source="auto",
            )
            return
        self.board.update_task(task["id"], handle=handle)

    def dispatch(self, run: dict[str, Any]) -> None:
        """Start ready tasks while worker slots and budget remain."""
        ctx = self.context_for(run)
        if ctx is None or run["status"] != "running" or self.closing(run["id"]):
            return
        target = ctx["target"]
        tasks = self.board.tasks(run["id"])
        slots = max_workers() - sum(1 for t in tasks if t["status"] == "in_progress")
        for task in self.board.ready_tasks(run["id"]):
            if slots <= 0:
                break
            left = self.turns_left(run, target)
            usd = self.usd_left(run)
            if (left is not None and left < 5) or (usd is not None and usd <= 0):
                break
            turns = min(int(task["turn_budget"] or TASK_TURNS), left) if left else TASK_TURNS
            self._start_worker(run, task, max(turns, 5))
            slots -= 1

    def _ingest_reports(
        self, run: dict[str, Any], task: dict[str, Any], run_dir: Path
    ) -> list[dict[str, Any]]:
        """Findings the worker filed with Strix's report tool -> the board (once each)."""
        known = {
            ref
            for f in self.board.findings(run["id"])
            for ref in str(f.get("report_ref") or "").split()
        }
        new: list[dict[str, Any]] = []
        # Striker pool (v0.9.0d): a report belongs to the Grid task its Striker ran.
        owners = {
            str(t["agent_id"]): t["id"]
            for t in self.board.tasks(run["id"])
            if t.get("agent_id") and t["id"] != task["id"]
        }
        for vuln in read_vulnerabilities(run_dir):
            if not isinstance(vuln, dict) or vuln.get("id") is None:
                continue
            ref = f"{task['id']}:{vuln['id']}"
            if ref in known:
                continue
            new.append(vuln)
            self.board.add_finding(
                run["id"],
                owners.get(str(vuln.get("agent_id") or ""), task["id"]),
                title=str(vuln.get("title") or "Untitled finding"),
                endpoint=vuln.get("endpoint") or vuln.get("target"),
                parameter=vuln.get("parameter"),
                method=vuln.get("method"),
                severity=norm_severity(vuln.get("severity")),
                cwe=vuln.get("cwe"),
                status="reported",
                summary=_clip(vuln.get("description"), 2000),
                report_ref=ref,
            )
        return new

    # -- mission mode (one Strix session; STEP 7B-2) --------------------------------

    def start_session(self, run: dict[str, Any], target: dict[str, Any], spec: Any) -> None:
        """Give a mission run's engine its Blackboard task, charter and agent limits.

        The whole session is one board task: its token lets every agent of the
        session record facts and leads and search the board. A resumed run reuses
        its task with a fresh token.
        """
        current = self.session_task(run["id"])
        if current is not None:
            fresh = secrets.token_urlsafe(24)
            self.board.update_task(current["id"], status="in_progress", token=fresh, ended_at=None)
            self._session_env(run, target, spec, current["id"], fresh)
            return
        task = self.board.add_task(
            run["id"],
            title=SESSION_TITLE,
            objective=str(target.get("goal") or "Find and prove the target's vulnerabilities."),
            turn_budget=max(int(run.get("max_turns") or 0), 1),
            created_by="main",
        )
        token = self.board.claim(task["id"])
        if token is None:  # a fresh task is always claimable
            raise RuntimeError("could not claim the mission session task")
        self._session_env(run, target, spec, task["id"], token)

    def _session_env(
        self, run: dict[str, Any], target: dict[str, Any], spec: Any, task_id: str, token: str
    ) -> None:
        spec.files[CHARTER_FILE] = charter_text(target, run)
        if run.get("spawn_mode") == "pool":
            # v0.9.0d Striker pool: the engine spawns Strikers from the Grid queue.
            spec.env.update(
                {
                    SPAWN_MODE_ENV: "pool",
                    STRIKER_TURNS_ENV: str(target.get("striker_turns") or 60),
                    STRIKER_MINUTES_ENV: str(target.get("striker_minutes") or 20),
                }
            )
        spec.env.update(
            {
                MISSION_ENV: "1",
                MISSION_WORKERS_ENV: str(target.get("max_workers") or DEFAULT_MISSION_WORKERS),
                MISSION_CHARTER_ENV: str(spec.workdir / CHARTER_FILE),
                URL_ENV: f"{internal_url()}/api/worker/{task_id}",
                TOKEN_ENV: token,
            }
        )

    def session_task(self, run_id: str) -> dict[str, Any] | None:
        """The mission's own task (pool tasks are its children, Sentinel tasks are notes)."""
        tasks = self.board.tasks(run_id)
        return next((t for t in tasks if not verify_finding_of(t) and not t.get("parent_id")), None)

    def sync_session(
        self, run: dict[str, Any], run_dir: Path | None, status: str | None
    ) -> list[dict[str, Any]]:
        """Filed reports -> the board; close the session task when the run ended.

        Returns the findings that were filed since the last sync (Main sends a Verifier).
        """
        task = self.session_task(run["id"])
        if task is None:
            return []
        new: list[dict[str, Any]] = []
        if run_dir is not None:
            new = self._ingest_reports(run, task, run_dir)
        if status is not None and task["status"] == "in_progress":
            ended = "done" if status == "completed" else "blocked"
            self.board.update_task(task["id"], status=ended, ended_at=now(), token=None)
        return new

    def verification(self, run_id: str) -> dict[str, str]:
        """Report id -> board status (reported / verified / false_positive) of a run."""
        out: dict[str, str] = {}
        for finding in self.board.findings(run_id):
            status = finding["status"]
            if status == "reported" and finding.get("verdict") == "unverified":
                status = "unverified"  # a Sentinel tried and could not decide
            for ref in str(finding.get("report_ref") or "").split():
                out[ref.rpartition(":")[2]] = status
        return out

    def run_findings(self, run_id: str) -> list[dict[str, Any]]:
        """The run's findings cache: every worker's filed reports, one per dedup key."""
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for task in self.board.tasks(run_id):
            run_dir = self.worker_run_dir(run_id, task["id"])
            if run_dir is None:
                continue
            vulns = [v for v in read_vulnerabilities(run_dir) if isinstance(v, dict)]
            for vuln, item in zip(vulns, compact_findings(vulns), strict=True):
                key = "|".join(
                    (
                        str(vuln.get("endpoint") or vuln.get("target") or ""),
                        str(vuln.get("parameter") or ""),
                        vuln_class(vuln.get("title"), vuln.get("cwe")),
                    )
                )
                if key in seen:
                    continue
                seen.add(key)
                out.append({**item, "id": f"{task['id']}:{item['id']}"})
        return out

    def _spooled(self, task: dict[str, Any], run_dir: Path) -> None:
        """Writes the worker could not deliver over HTTP (spooled to disk)."""
        folder = spool_dir(run_dir)
        if not folder.is_dir():
            return
        for path in sorted(folder.glob("*.json")):
            try:
                item = json.loads(path.read_text(encoding="utf-8"))
                apply_worker_write(self.board, task, str(item["kind"]), dict(item["payload"]))
            except (OSError, ValueError, KeyError, TypeError):
                logger.warning("bad spooled blackboard write %s", path)
            with contextlib.suppress(OSError):
                path.rename(path.with_suffix(".done"))

    def _artifacts(
        self, run: dict[str, Any], task: dict[str, Any], run_dir: Path | None
    ) -> list[str]:
        """Index the worker's raw logs (transcript + engine log) for search."""
        workdir = self.worker_workdir(run["id"], task["id"])
        ids: list[str] = []
        if run_dir is not None:
            text = transcript_text(run_dir)
            if text:
                path = workdir / "transcript.txt"
                path.write_text(text, encoding="utf-8")
                art = self.board.add_artifact(
                    run["id"],
                    task["id"],
                    kind="transcript",
                    title=f"Transcript: {task['title']}",
                    path=str(path.relative_to(self.data)),
                    content=text,
                    size=len(text.encode("utf-8")),
                )
                ids.append(art["id"])
        log = workdir / "engine.log"
        if log.is_file():
            content = log.read_text(encoding="utf-8", errors="replace")
            art = self.board.add_artifact(
                run["id"],
                task["id"],
                kind="engine_log",
                title=f"Engine log: {task['title']}",
                path=str(log.relative_to(self.data)),
                content=content[-TRANSCRIPT_CHARS:],
                size=log.stat().st_size,
            )
            ids.append(art["id"])
        return ids

    def _finish_worker(self, run: dict[str, Any], task: dict[str, Any], code: int) -> None:
        run_dir = self.worker_run_dir(run["id"], task["id"])
        summary = read_run_summary(run_dir) if run_dir else {}
        raw_usage = summary.get("llm_usage")
        usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
        if run_dir is not None:
            self._spooled(task, run_dir)
            self._ingest_reports(run, task, run_dir)
        handoff = self.board.handoff_for(task["id"])
        if handoff is None:
            handoff = self.board.write_handoff(
                task,
                source="auto",
                **auto_handoff(
                    run,
                    code,
                    run_dir,
                    self.worker_workdir(run["id"], task["id"]),
                    stopped_by_planner=str(task.get("note") or "").startswith(STOPPED_NOTE),
                ),
            )
        artifact_ids = self._artifacts(run, task, run_dir)
        self.board.refresh_handoff_links(task["id"], artifact_ids)
        handoff = self.board.handoff_for(task["id"]) or handoff
        self.board.update_task(
            task["id"],
            status=handoff["status"],
            exit_code=code,
            ended_at=now(),
            token=None,
            turns_used=int(usage.get("requests") or task["turn_budget"]),
            cost_usd=float(usage.get("cost") or 0),
        )
        # The Planner reads the handoff on its next wake (``_wake``).

    def tick(self, run: dict[str, Any]) -> dict[str, Any]:  # noqa: PLR0912
        """One poll of a mission; returns the run's updates (status, findings, cost)."""
        updates: dict[str, Any] = {}
        for task in self.board.tasks(run["id"]):
            if task["status"] != "in_progress":
                continue
            run_dir = self.worker_run_dir(run["id"], task["id"])
            if run_dir is not None:
                self._ingest_reports(run, task, run_dir)
            code = self.launcher.poll(task["handle"]) if task.get("handle") else -1
            if code is not None:
                self._finish_worker(run, task, code)
        run = self.store.get_run(run["id"]) or run
        stopping = run["status"] == "stopping"
        self._collect(run)
        run = self.store.get_run(run["id"]) or run
        if not stopping:
            for task in self.board.dead_tasks(run["id"]):
                self.board.update_task(
                    task["id"], status="cancelled", note="a prerequisite was blocked or cancelled"
                )
            self._expire_decisions(run)
            self._wake(run)
            self.dispatch(run)
        tasks = self.board.tasks(run["id"])
        findings = self.run_findings(run["id"])
        if findings != run["findings"]:
            updates["findings"] = findings
        cost = sum(float(t["cost_usd"] or 0) for t in tasks) + self._live_cost(run, tasks)
        cost = round(cost + self.board.brain_cost(run["id"]), 6)
        if cost != (run.get("cost_usd") or 0):
            updates["cost_usd"] = cost
        if any(t["status"] == "in_progress" for t in tasks):
            return updates
        if stopping:
            self._jobs.pop(run["id"], None)  # a late Planner / Main answer is dropped
            self._cancel_pending(run["id"], "the run was stopped")
            if not self.report_path(run["id"]).exists():
                self._write_report(
                    run, plain_report(self.view(run), self._outcome(run, stopped=True))
                )
            updates.update(status="stopped", ended_at=now(), exit_code=0)
            return updates
        if run["id"] in self._jobs or not self._finished(run):
            return updates
        if not self.report_path(run["id"]).exists():
            return updates  # ``_wake`` starts Main's report
        self._cancel_pending(run["id"], "the mission ended")
        updates.update(status="completed", ended_at=now(), exit_code=0)
        return updates

    # -- planner and main (brain) --------------------------------------------------

    def report_path(self, run_id: str) -> Path:
        return self.run_workdir(run_id) / REPORT_FILE

    def closing(self, run_id: str) -> bool:
        """Main (or the operator) chose to finish: no new workers, no new plans."""
        return any(e["kind"] == "finish" for e in self.board.events(run_id, actor="main"))

    def _brain(self, run: dict[str, Any]) -> Brain | None:
        if self.brain_for is not None:
            return self.brain_for(run)
        if not use_llm():
            return None
        ctx = self.context_for(run)
        if ctx is None:
            return None
        return Brain(llm_completion(ctx["llm"], str(run["model"])))

    def view(
        self,
        run: dict[str, Any],
        new_handoffs: list[dict[str, Any]] | None = None,
        decisions: list[dict[str, Any]] | None = None,
    ) -> MissionView:
        """What a Planner / Main call reads, rebuilt from the board each time."""
        plans = [e for e in self.board.events(run["id"], actor="planner") if e["kind"] == "plan"]
        ctx = self.context_for(run)
        target = ctx["target"] if ctx else {}
        run = self.store.get_run(run["id"]) or run
        total = self.turn_budget(run, target) if target else 0
        used = self.turns_used(run["id"])
        tasks = self.board.tasks(run["id"])
        open_tasks = sum(1 for t in tasks if t["status"] in ("pending", "in_progress"))
        budget = [
            f"Turns used {used} of {total or 'unlimited'}"
            + (f" ({max(total - used, 0)} left)" if total else ""),
            f"Tasks on the board: {len(tasks)} of at most {MAX_TASKS} ({open_tasks} open)",
            f"Workers at once: {max_workers()} · default turns per task: {TASK_TURNS}",
        ]
        usd = float(run.get("budget_usd") or 0)
        if usd > 0:
            budget.append(f"USD: {usd - (self.usd_left(run) or 0):.2f} spent of {usd:.2f}")
        return MissionView(
            charter=charter_text(target, run) if target else "(target removed)",
            budget="\n".join(budget),
            tasks=tasks,
            handoffs={h["task_id"]: h for h in self.board.handoffs(run["id"])},
            new_handoffs=new_handoffs or [],
            brief=self.board.brief(run["id"], max_facts=150, max_findings=60),
            findings=[f for f in self.board.findings(run["id"]) if f["status"] != "false_positive"],
            guidance=main_guidance(self.board, run["id"]),
            decisions=decisions or [],
            memo=str(plans[-1]["detail"].get("memo") or "") if plans else "",
            history=[_clip(e["summary"], 300) for e in plans[-5:]],
        )

    def _submit(self, run: dict[str, Any], kind: str, fn: Callable[[], Any], **meta: Any) -> None:
        self._jobs[run["id"]] = _Job(kind=kind, future=self._pool.submit(fn), meta=meta)

    def _job_done(self, run_id: str, *, wait: bool) -> _Job | None:
        job = self._jobs.get(run_id)
        if job is None or (not wait and not job.future.done()):
            return None
        return self._jobs.pop(run_id)

    def _collect(self, run: dict[str, Any]) -> None:
        """Apply a finished Planner / Main call (in the poll loop, never in its thread)."""
        job = self._job_done(run["id"], wait=False)
        if job is None:
            return
        try:
            result = job.future.result()
            error = None
        except Exception as exc:  # noqa: BLE001  # any LLM failure falls back
            logger.warning("%s call of run %s failed: %s", job.kind, run["id"], exc)
            result, error = None, str(exc) or type(exc).__name__
        handler = getattr(self, f"_after_{job.kind}")
        handler(run, result, error, **job.meta)

    def _wake(self, run: dict[str, Any]) -> None:  # noqa: PLR0911
        """Start the next Planner / Main step the mission needs (one at a time per run)."""
        if run["id"] in self._jobs or run["status"] != "running":
            return
        self._budget_checkpoints(run)
        if self._handle_answers(run):
            return
        brain = self._brain(run)
        if self._critical_checkpoint(run, brain):
            return
        for decision in self.board.decisions(run["id"], status="main"):
            if brain is None:
                self._to_operator(run, decision, decision["default_option"], "")
                continue
            view = self.view(run)
            self._submit(
                run,
                "fork",
                partial(brain.fork, view, _escalation(decision)),
                decision_id=decision["id"],
            )
            return
        if brain is not None and self._review_needed(run):
            self._review(run, brain)
            return
        if self._plan_needed(run):
            self._plan(run, brain)
            return
        if self._extend_needed(run):
            self._ask_extend(run, brain)
            return
        if self._finished(run) and not self.report_path(run["id"]).exists():
            outcome = self._outcome(run, stopped=False)
            view = self.view(run)
            if brain is None:
                self._write_report(run, plain_report(view, outcome))
            else:
                self._submit(run, "report", partial(brain.report, view, outcome), outcome=outcome)

    # -- planner --

    def _plan_needed(self, run: dict[str, Any]) -> bool:
        if self.closing(run["id"]):
            # Finishing: handoffs from the last workers are read by the report only.
            self.board.mark_planned([h["id"] for h in self.board.unplanned_handoffs(run["id"])])
            return False
        seeded = bool(self.board.tasks(run["id"])) or any(
            e["kind"] == "plan" for e in self.board.events(run["id"], actor="planner")
        )
        return (
            not seeded
            or bool(self.board.unplanned_handoffs(run["id"]))
            or any(d["kind"] == "escalation" for d in self.board.unhandled_decisions(run["id"]))
            or self._reported_count(run["id"]) > self._reported_seen(run["id"])
            or self._replan_requested(run["id"])
        )

    def _last(self, run_id: str, actor: str, kind: str) -> dict[str, Any] | None:
        found = [e for e in self.board.events(run_id, actor=actor) if e["kind"] == kind]
        return found[-1] if found else None

    def _replan_requested(self, run_id: str) -> bool:
        """Main asked the Planner to plan again after its last plan."""
        ask = self._last(run_id, "main", "replan")
        last = self._last(run_id, "planner", "plan")
        return ask is not None and (last is None or ask["created_at"] > last["created_at"])

    def _reported_count(self, run_id: str) -> int:
        """Findings a worker proved and filed (not just suspected leads)."""
        return sum(
            1 for f in self.board.findings(run_id) if f["status"] in ("reported", "verified")
        )

    def _reported_seen(self, run_id: str) -> int:
        plans = [e for e in self.board.events(run_id, actor="planner") if e["kind"] == "plan"]
        return int(plans[-1]["detail"].get("reported") or 0) if plans else 0

    def _plan(self, run: dict[str, Any], brain: Brain | None) -> None:
        handoffs = self.board.unplanned_handoffs(run["id"])
        decisions = [
            d for d in self.board.unhandled_decisions(run["id"]) if d["kind"] == "escalation"
        ]
        first = not self.board.tasks(run["id"])
        reported = self._reported_count(run["id"])
        meta: dict[str, Any] = {
            "handoff_ids": [h["id"] for h in handoffs],
            "decision_ids": [d["id"] for d in decisions],
            "first": first,
            "reported": reported,
            "replan": self._replan_requested(run["id"]),
        }
        if brain is None:
            self._after_plan(run, None, None, rules=True, **meta)
            return
        view = self.view(run, handoffs, decisions)
        new_reports = reported - self._reported_seen(run["id"])
        if new_reports > 0 and not first:
            view.wake = (
                f"{new_reports} new finding(s) were reported (proved) since your last wake. "
                "Check the operator instructions' stop conditions first."
            )
        self._submit(run, "plan", partial(brain.plan, view, first=first), **meta)

    def _after_plan(
        self,
        run: dict[str, Any],
        plan: Plan | None,
        error: str | None,
        *,
        handoff_ids: list[str],
        decision_ids: list[str],
        first: bool,
        reported: int = 0,
        replan: bool = False,
        rules: bool = False,
    ) -> None:
        if plan is None:
            plan = self._rules_plan(run, handoff_ids, first=first)
            plan.source = "rules" if rules else "fallback"
            plan.error = error
        elif first and not plan.tasks:
            plan.rules_tasks = self._rules_plan(
                run, [], first=True
            ).rules_tasks  # never start empty
        added, cancelled = self._apply_plan(run, plan)
        self.board.mark_planned(handoff_ids)
        for decision_id in decision_ids:
            self.board.mark_handled(decision_id)
        summary = plan.summary or (f"Added {len(added)} task(s)." if added else "No new tasks.")
        if plan.source == "fallback":
            summary = (
                f"The planner call failed ({_clip(error, 200)}); used the fixed rules. {summary}"
            )
        self.board.add_event(
            run["id"],
            actor="planner",
            kind="plan",
            summary=summary,
            detail={
                "source": plan.source,
                "added": added,
                "cancelled": cancelled,
                "escalated": bool(plan.escalate),
                "finished": plan.finished,
                "handoffs": handoff_ids,
                "reported": reported,
                "stop_workers": plan.stop_workers,
                "memo": plan.memo,
                "replan": replan,
                "summary_full": plan.summary,
            },
            cost_usd=plan.cost_usd or None,
        )
        if plan.finished and plan.stop_workers:
            self._stop_workers(run, f"{STOPPED_NOTE}: the mission's stop condition is met")
            self._close(run, f"Finishing: the Planner reports the stop condition is met. {summary}")

    def _stop_workers(self, run: dict[str, Any], note: str) -> None:
        for task in self.board.tasks(run["id"]):
            if task["status"] == "in_progress" and task.get("handle"):
                self.board.update_task(task["id"], note=note)
                with contextlib.suppress(Exception):
                    self.launcher.stop(task["handle"])

    def _rules_plan(self, run: dict[str, Any], handoff_ids: list[str], *, first: bool) -> Plan:
        """The 7A rules as a Plan (no LLM, or the LLM call failed)."""
        plan = Plan(summary="", source="rules")
        planned: list[PlannedTask] = []
        if first:
            ctx = self.context_for(run)
            planned += self.planner.seed(run, ctx["target"]) if ctx else []
        for handoff_id in handoff_ids:
            handoff = self.board.get_handoff(handoff_id)
            task = self.board.get_task(handoff["task_id"]) if handoff else None
            if handoff is not None and task is not None:
                planned += self.planner.on_handoff(run, task, handoff, self.board)
        plan.summary = (
            f"Rules: {len(planned)} task(s) from the seed and handoffs."
            if planned
            else "Rules: no new tasks."
        )
        plan.rules_tasks = planned
        return plan

    def _apply_plan(
        self, run: dict[str, Any], plan: Plan
    ) -> tuple[list[dict[str, str]], list[str]]:
        """Put a plan on the board: new tasks (deduplicated), cancels, escalation."""
        tasks = self.board.tasks(run["id"])
        by_id = {t["id"]: t for t in tasks}
        taken = {_norm_title(t["title"]) for t in tasks if t["status"] != "cancelled"}
        refs: dict[str, str] = {}
        added: list[dict[str, str]] = []
        count = len(tasks)
        pending = sum(1 for t in tasks if t["status"] == "pending")
        cancel_ids = {task_id for task_id, _ in plan.cancel}
        pending -= sum(1 for t in tasks if t["status"] == "pending" and t["id"] in cancel_ids)
        for planned in plan.rules_tasks:
            if count >= MAX_TASKS or pending >= MAX_PENDING:
                break
            if _norm_title(planned.title) in taken and planned.parent_id is None:
                continue
            task = self._add(run, planned, created_by="planner")
            taken.add(_norm_title(planned.title))
            added.append({"id": task["id"], "title": task["title"]})
            count += 1
            pending += 1
        for item in plan.tasks:
            if count >= MAX_TASKS or pending >= MAX_PENDING:
                break
            parent = by_id.get(item.continue_from or "")
            handoff = self.board.handoff_for(parent["id"]) if parent else None
            if _norm_title(item.title) in taken and handoff is None:
                continue
            after = [refs.get(a) or (a if a in by_id else "") for a in item.after]
            if parent is not None and parent["status"] in ("pending", "in_progress"):
                after.append(parent["id"])
            role = item.role if item.role in ROLES else guess_role(f"{item.title} {item.objective}")
            task = self._add(
                run,
                PlannedTask(
                    title=item.title,
                    objective=item.objective,
                    role=role,
                    prerequisites=tuple(dict.fromkeys(a for a in after if a)),
                    priority=item.priority,
                    parent_id=parent["id"] if parent else None,
                    from_handoff_id=handoff["id"] if handoff else None,
                    turns=item.turns or TASK_TURNS,
                ),
                created_by="planner",
            )
            refs[item.ref] = task["id"]
            by_id[task["id"]] = task
            taken.add(_norm_title(item.title))
            added.append({"id": task["id"], "title": task["title"]})
            count += 1
            pending += 1
        cancelled: list[str] = []
        cancels = list(plan.cancel)
        if plan.finished and not added:
            new_ids = {a["id"] for a in added}
            cancels += [
                (t["id"], "the planner closed the mission")
                for t in self.board.tasks(run["id"])
                if t["status"] == "pending" and t["id"] not in new_ids
            ]
        for task_id, reason in cancels:
            found = by_id.get(task_id) or self.board.get_task(task_id)
            if found and found["run_id"] == run["id"] and found["status"] == "pending":
                note = (
                    f"cancelled by the planner: {reason}" if reason else "cancelled by the planner"
                )
                self.board.update_task(task_id, status="cancelled", note=_clip(note, 300))
                cancelled.append(task_id)
        if plan.escalate:
            self.board.add_decision(
                run["id"],
                kind="escalation",
                question=plan.escalate["question"],
                options=plan.escalate["options"],
                default_option=plan.escalate["recommended"],
                timeout_seconds=DECISION_SECONDS,
                detail={"from": "planner"},
                status="main",
            )
        return added, cancelled

    # -- main: review (Main leads: it checks every plan and every operator instruction) --

    def operator_message(self, run: dict[str, Any], text: str) -> dict[str, Any]:
        """A Thunderline message in a blackboard run: a standing instruction for Main."""
        return self.board.add_event(
            run["id"], actor="operator", kind="instruction", summary=_clip(text, 2000)
        )

    def _review_items(self, run_id: str) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        last = self._last(run_id, "main", "review")
        upto = str(last["detail"].get("upto") or "") if last else ""
        instructions = [
            e
            for e in self.board.events(run_id, actor="operator")
            if e["kind"] == "instruction" and e["created_at"] > upto
        ]
        plans = [
            e
            for e in self.board.events(run_id, actor="planner")
            if e["kind"] == "plan"
            and e["created_at"] > upto
            and e["detail"].get("source") != "rules"
            and (
                e["detail"].get("added")
                or e["detail"].get("cancelled")
                or e["detail"].get("finished")
            )
        ]
        return instructions, plans[-1] if plans else None

    def _review_needed(self, run: dict[str, Any]) -> bool:
        if self.closing(run["id"]):
            return False
        instructions, plan = self._review_items(run["id"])
        return bool(instructions or plan)

    def _review(self, run: dict[str, Any], brain: Brain) -> None:
        instructions, plan_event = self._review_items(run["id"])
        stamps = [e["created_at"] for e in instructions] + (
            [plan_event["created_at"]] if plan_event else []
        )
        plan = None
        if plan_event is not None:
            detail = plan_event["detail"]
            plan = {
                "summary": detail.get("summary_full") or plan_event["summary"],
                "added": detail.get("added"),
                "cancelled": detail.get("cancelled"),
                "finished": detail.get("finished"),
                "memo": detail.get("memo"),
            }
        view = self.view(run)
        self._submit(
            run,
            "review",
            partial(
                brain.review, view, plan=plan, instructions=[e["summary"] for e in instructions]
            ),
            upto=max(stamps),
            operator=bool(instructions),
            reply_to=instructions[-1]["id"] if instructions else None,
            replan_ok=bool(instructions) or not (plan_event and plan_event["detail"].get("replan")),
        )

    def _after_review(
        self,
        run: dict[str, Any],
        result: Any,
        error: str | None,
        *,
        upto: str,
        operator: bool,
        replan_ok: bool,
        reply_to: str | None = None,
    ) -> None:
        run_id = run["id"]
        if result is None:
            note = f"Main could not review ({_clip(error, 200)}); the plan stands."
            self.board.add_event(
                run_id, actor="main", kind="review", summary=note, detail={"upto": upto}
            )
            if operator:
                self.board.add_event(
                    run_id,
                    actor="main",
                    kind="reply",
                    summary=NOTED_REPLY,
                    detail={"reply_to": reply_to},
                )
            return
        answer, cost = result
        actions: list[str] = []
        tasks = {t["id"]: t for t in self.board.tasks(run_id)}
        for task_id in answer["cancel"]:
            task = tasks.get(task_id)
            if task and task["status"] == "pending":
                self.board.update_task(task_id, status="cancelled", note="cancelled by Main")
                actions.append(f"cancelled {task_id}")
        for task_id in answer["stop"]:
            task = tasks.get(task_id)
            if task and task["status"] == "in_progress" and task.get("handle"):
                self.board.update_task(task_id, note=f"{STOPPED_NOTE}: Main stopped it")
                with contextlib.suppress(Exception):
                    self.launcher.stop(task["handle"])
                actions.append(f"stopped {task_id}")
        summary = answer["note"] or ("Plan approved." if not actions else "Changed the plan.")
        if actions:
            summary += f" ({', '.join(actions)})"
        self.board.add_event(
            run_id,
            actor="main",
            kind="review",
            summary=summary,
            detail={"upto": upto, "actions": actions},
            cost_usd=cost or None,
        )
        if answer["reply"] or operator:
            self.board.add_event(
                run_id,
                actor="main",
                kind="reply",
                summary=answer["reply"] or NOTED_REPLY,
                detail={"reply_to": reply_to},
            )
        if answer["directive"]:
            self.board.add_event(
                run_id, actor="main", kind="directive", summary=answer["directive"]
            )
        if answer["finish"]:
            self._stop_workers(run, f"{STOPPED_NOTE}: Main finished the mission")
            self._close(run, f"Finishing: Main ended the mission. {answer['note']}".strip())
            return
        if (answer["replan"] or (operator and (answer["directive"] or actions))) and replan_ok:
            self.board.add_event(
                run_id, actor="main", kind="replan", summary="Asked the Planner to plan again."
            )

    # -- main: forks --

    def _to_operator(
        self, run: dict[str, Any], decision: dict[str, Any], default: str, note: str
    ) -> None:
        question = decision["question"]
        if note:
            question += f"\n\nMain: {note}"
        self.board.ask_operator(
            decision["id"],
            default_option=default,
            timeout_seconds=DECISION_SECONDS,
            detail={"main_note": note},
            question=question,
        )
        self.board.add_event(
            run["id"],
            actor="main",
            kind="ask",
            summary=f"Asked the operator: {_clip(decision['question'], 300)}",
            detail={"decision_id": decision["id"], "default": default},
        )

    def _after_fork(
        self, run: dict[str, Any], result: Any, error: str | None, *, decision_id: str
    ) -> None:
        decision = self.board.get_decision(decision_id)
        if decision is None or decision["status"] != "main":
            return
        if result is None:
            self._to_operator(
                run,
                decision,
                decision["default_option"],
                f"(Main could not decide: {_clip(error, 200)})",
            )
            return
        answer, cost = result
        if answer["ask_operator"]:
            self._to_operator(run, decision, answer["answer"], answer["guidance"])
            if cost:
                self.board.add_event(
                    run["id"],
                    actor="main",
                    kind="cost",
                    summary="Main read the fork.",
                    cost_usd=cost,
                )
            return
        self.board.answer_decision(decision_id, answer["answer"], by="main")
        self.board.add_event(
            run["id"],
            actor="main",
            kind="decision",
            summary=(
                f"{_clip(decision['question'], 200)} → {answer['answer']}. {answer['guidance']}"
            ).strip(),
            detail={"decision_id": decision_id},
            cost_usd=cost or None,
        )

    def _handle_answers(self, run: dict[str, Any]) -> bool:
        """Answered "extend the budget?" questions take effect here (no LLM)."""
        acted = False
        for decision in self.board.unhandled_decisions(run["id"]):
            if decision["kind"] != "extend":
                continue
            extra = int(decision["detail"].get("extra_turns") or 0)
            answer = str(decision.get("answer") or "")
            self.board.mark_handled(decision["id"])
            who = "the operator" if decision.get("answered_by") == "operator" else "the timeout"
            if answer.startswith("Extend") and extra > 0:
                ctx = self.context_for(run)
                total = self.turn_budget(run, ctx["target"]) if ctx else 0
                self.store.update_run(run["id"], board_turns=total + extra)
                self.board.add_event(
                    run["id"],
                    actor="main",
                    kind="extend",
                    summary=f"Turn budget extended by {extra} to {total + extra} ({who}).",
                    detail={"decision_id": decision["id"]},
                )
            else:
                self._close(run, f"Finishing: the turn budget is used up ({who} chose to finish).")
            acted = True
        return acted

    def _close(self, run: dict[str, Any], summary: str) -> None:
        self.board.add_event(run["id"], actor="main", kind="finish", summary=summary)
        self._cancel_pending(run["id"], "Main closed the mission")

    def _cancel_pending(self, run_id: str, note: str) -> None:
        for task in self.board.tasks(run_id):
            if task["status"] == "pending":
                self.board.update_task(task["id"], status="cancelled", note=note)

    def _expire_decisions(self, run: dict[str, Any]) -> None:
        for decision in self.board.expired_decisions(run["id"]):
            if self.board.answer_decision(decision["id"], decision["default_option"], by="timeout"):
                self.board.add_event(
                    run["id"],
                    actor="operator",
                    kind="timeout",
                    summary=f"No answer in time; went with: {decision['default_option']}",
                    detail={"decision_id": decision["id"]},
                )

    # -- main: budget --

    def _budget_checkpoints(self, run: dict[str, Any]) -> None:
        ctx = self.context_for(run)
        total = self.turn_budget(run, ctx["target"]) if ctx else 0
        if not total:
            return
        used = self.turns_used(run["id"])
        done = max(
            (
                int(e["detail"].get("step") or 0)
                for e in self.board.events(run["id"], actor="main")
                if e["kind"] == "budget" and int(e["detail"].get("total") or 0) == total
            ),
            default=0,
        )
        crossed = [step for step in BUDGET_STEPS if used * 100 >= total * step and step > done]
        if not crossed:
            return
        step = crossed[-1]  # one checkpoint per poll, the highest step reached
        findings = self.board.findings(run["id"])
        strong = sum(1 for f in findings if f["status"] in ("reported", "verified"))
        self.board.add_event(
            run["id"],
            actor="main",
            kind="budget",
            summary=f"Checkpoint: {step}% of the turn budget used ({used}/{total}); "
            f"{len(findings)} finding(s) on the board, {strong} reported.",
            detail={"step": step, "used": used, "total": total},
        )

    def _out_of_turns(self, run: dict[str, Any]) -> bool:
        ctx = self.context_for(run)
        left = self.turns_left(run, ctx["target"]) if ctx else 0
        return left is not None and left < 5

    def _out_of_usd(self, run: dict[str, Any]) -> bool:
        usd = self.usd_left(run)
        return usd is not None and usd <= 0

    def _extend_needed(self, run: dict[str, Any]) -> bool:
        if self.closing(run["id"]) or not self._out_of_turns(run) or self._out_of_usd(run):
            return False
        if any(t["status"] == "in_progress" for t in self.board.tasks(run["id"])):
            return False  # ask once the running workers have handed off
        if not self.board.ready_tasks(run["id"]):
            return False
        return not any(
            d["kind"] == "extend" and (d["status"] in ("pending", "main") or not d["handled"])
            for d in self.board.decisions(run["id"])
        )

    def _ask_extend(self, run: dict[str, Any], brain: Brain | None) -> None:
        ctx = self.context_for(run)
        base = mission_turns(ctx["target"].get("run_level", "")) if ctx else 0
        extra = max(base // 2, TASK_TURNS * 2)
        if brain is None:
            self._after_extend(run, None, None, extra=extra)
            return
        view = self.view(run)
        self._submit(run, "extend", partial(brain.extend, view, extra), extra=extra)

    def _after_extend(
        self, run: dict[str, Any], result: Any, error: str | None, *, extra: int
    ) -> None:
        del error
        ready = len(self.board.ready_tasks(run["id"]))
        question = (
            f"The turn budget is used up and {ready} task(s) are still waiting. "
            f"Extend the budget by {extra} turns, or finish now and write the report?"
        )
        recommend = True
        cost = 0.0
        if result is not None:
            answer, cost = result
            question = answer["question"] or question
            recommend = answer["recommend_extend"]
        extend = EXTEND_OPTION.format(turns=extra)
        decision = self.board.add_decision(
            run["id"],
            kind="extend",
            question=question,
            options=[extend, FINISH_OPTION],
            # No answer in time: finish (never spend more than the operator set unasked).
            default_option=FINISH_OPTION,
            timeout_seconds=DECISION_SECONDS,
            detail={"extra_turns": extra, "recommended": extend if recommend else FINISH_OPTION},
        )
        self.board.add_event(
            run["id"],
            actor="main",
            kind="ask",
            summary=f"Turn budget used up; asked the operator to extend by {extra} turns "
            f"(Main recommends: {'extend' if recommend else 'finish'}).",
            detail={"decision_id": decision["id"]},
            cost_usd=cost or None,
        )

    # -- main: critical findings --

    def _critical_checkpoint(self, run: dict[str, Any], brain: Brain | None) -> bool:
        seen = {
            str(e["detail"].get("finding_id"))
            for e in self.board.events(run["id"], actor="main")
            if e["kind"] == "critical"
        }
        for finding in self.board.findings(run["id"]):
            if finding["severity"] != "critical" or finding["status"] not in (
                "reported",
                "verified",
            ):
                continue
            if finding["id"] in seen:
                continue
            if brain is None:
                self._after_critical(run, None, None, finding_id=finding["id"])
                return False
            view = self.view(run)
            self._submit(
                run,
                "critical",
                partial(brain.critical, view, finding),
                finding_id=finding["id"],
            )
            return True
        return False

    def _after_critical(
        self, run: dict[str, Any], result: Any, error: str | None, *, finding_id: str
    ) -> None:
        del error
        finding = next((f for f in self.board.findings(run["id"]) if f["id"] == finding_id), None)
        title = finding["title"] if finding else finding_id
        self.board.add_event(
            run["id"],
            actor="main",
            kind="critical",
            summary=f"Checkpoint: Critical finding reported: {title}",
            detail={"finding_id": finding_id},
        )
        if result is not None:
            guidance, cost = result
            if guidance:
                self.board.add_event(
                    run["id"],
                    actor="main",
                    kind="guidance",
                    summary=guidance,
                    detail={"finding_id": finding_id},
                    cost_usd=cost or None,
                )

    # -- main: end of mission --

    def _finished(self, run: dict[str, Any]) -> bool:  # noqa: PLR0911
        """Nothing left to run, plan or ask (the report may still be missing)."""
        run_id = run["id"]
        if any(t["status"] == "in_progress" for t in self.board.tasks(run_id)):
            return False
        if self.board.unplanned_handoffs(run_id) and not self.closing(run_id):
            return False
        if self._replan_requested(run_id) and not self.closing(run_id):
            return False
        if self._brain(run) is not None and self._review_needed(run):
            return False
        if any(
            not d["handled"] or d["status"] in ("pending", "main")
            for d in self.board.decisions(run_id)
        ):
            return False
        if self.closing(run_id) or self._out_of_usd(run):
            return True
        # Ready tasks: dispatch starts them, or Main asks to extend the budget.
        return not self.board.ready_tasks(run_id)

    def _outcome(self, run: dict[str, Any], *, stopped: bool) -> str:
        tasks = self.board.tasks(run["id"])
        counts: dict[str, int] = {}
        for task in tasks:
            counts[task["status"]] = counts.get(task["status"], 0) + 1
        state = ", ".join(f"{n} {s}" for s, n in sorted(counts.items())) or "no tasks"
        if stopped:
            why = "The operator stopped the run."
        elif self._out_of_usd(run):
            why = "The USD budget was used up."
        elif self.closing(run["id"]):
            why = "Main closed the mission when the turn budget ran out."
        else:
            why = "The planner had no more tasks to run."
        return f"{why} Tasks: {state}. Turns used: {self.turns_used(run['id'])}."

    def _after_report(
        self, run: dict[str, Any], result: Any, error: str | None, *, outcome: str
    ) -> None:
        if result is None:
            text = plain_report(self.view(run), outcome)
            text += f"\n_Main could not write this report with the LLM ({_clip(error, 200)})._\n"
            cost = 0.0
        else:
            text, cost = result
        self._write_report(run, text, cost)

    def _write_report(self, run: dict[str, Any], text: str, cost: float = 0.0) -> None:
        path = self.report_path(run["id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        self.board.add_event(
            run["id"],
            actor="main",
            kind="report",
            summary="Main wrote the final report.",
            detail={"path": str(path.relative_to(self.data)), "chars": len(text)},
            cost_usd=cost or None,
        )

    def _live_cost(self, run: dict[str, Any], tasks: list[dict[str, Any]]) -> float:
        total = 0.0
        for task in tasks:
            if task["status"] != "in_progress":
                continue
            run_dir = self.worker_run_dir(run["id"], task["id"])
            usage = (read_run_summary(run_dir) if run_dir else {}).get("llm_usage")
            if isinstance(usage, dict) and isinstance(usage.get("cost"), int | float):
                total += float(usage["cost"])
        return total


# -- worker writes (HTTP API and spooled files) ----------------------------------------


def apply_worker_write(  # noqa: PLR0911 - one return per kind of write
    board: Board, task: dict[str, Any], kind: str, payload: dict[str, Any]
) -> dict[str, Any]:
    """One write a worker sent: ``facts``, ``findings`` (a lead) or ``handoff``."""
    run_id = task["run_id"]
    if kind == "facts":
        raw = payload.get("facts")
        items: list[Any] = raw if isinstance(raw, list) else []
        saved = [
            board.add_fact(
                run_id,
                task["id"],
                kind=str(item.get("kind") or "note"),
                value=str(item.get("value") or ""),
                detail=item.get("detail"),
            )
            for item in items[:40]
            if isinstance(item, dict) and str(item.get("value") or "").strip()
        ]
        return {
            "success": True,
            "recorded": sum(1 for f in saved if not f["duplicate"]),
            "already_known": sum(1 for f in saved if f["duplicate"]),
        }
    if kind == "findings":
        finding = board.add_finding(
            run_id,
            task["id"],
            title=str(payload.get("title") or "Suspected issue"),
            endpoint=payload.get("endpoint"),
            parameter=payload.get("parameter"),
            method=payload.get("method"),
            severity=norm_severity(payload.get("severity")),
            klass=payload.get("vuln_class"),
            status="suspected",
            summary=payload.get("summary"),
        )
        return {
            "success": True,
            "finding_id": finding["id"],
            "duplicate": finding["duplicate"],
            "status": finding["status"],
        }
    if kind == "handoff":
        handoff = board.write_handoff(
            task,
            status=str(payload.get("status") or "partial"),
            summary=str(payload.get("summary") or ""),
            tried=payload.get("tried"),
            next_steps=payload.get("next_steps"),
            blocker=payload.get("blocker"),
            source="worker",
        )
        return {"success": True, "handoff_id": handoff["id"], "status": handoff["status"]}
    if kind == "verify" and verify_finding_of(task):
        return _sentinel_verdict(board, task, payload)
    if kind == "verify":
        verdict = str(payload.get("verdict") or "inconclusive")
        evidence = _clip(payload.get("evidence"), 8000)
        found = board.verify_finding(run_id, str(payload.get("report_id") or ""), verdict)
        picked = board.get_finding(str(payload.get("finding_id") or "").strip())
        if picked is not None and picked["run_id"] == run_id:
            # A Grid finding the operator sent a Sentinel for (v0.9.0c).
            mapped = verdict if verdict in ("verified", "false_positive") else "unverified"
            found = board.set_verdict(picked["id"], mapped, note=evidence, verify_run_id=run_id)
        if found is None:
            return {"success": False, "error": "no finding has that report id or Grid id"}
        board.add_event(
            run_id,
            actor="verifier",
            kind="verify",
            summary=f"{found['title']}: {verdict.replace('_', ' ')}",
            detail={"finding_id": found["id"], "evidence": evidence},
        )
        return {"success": True, "finding_id": found["id"], "status": found["status"]}
    return {"success": False, "error": f"unknown write {kind}"}


VERIFY_NOTE = "verify:"  # bb_tasks.note of an on-demand Sentinel task: verify:<finding id>


def verify_finding_of(task: dict[str, Any]) -> str | None:
    """The Grid finding an on-demand Sentinel task verifies, or None for other tasks."""
    note = str(task.get("note") or "")
    return note[len(VERIFY_NOTE) :].strip() or None if note.startswith(VERIFY_NOTE) else None


def _sentinel_verdict(
    board: Board, task: dict[str, Any], payload: dict[str, Any]
) -> dict[str, Any]:
    """An on-demand Sentinel's verdict: the finding, the task's Relay, a Grid event."""
    finding_id = verify_finding_of(task) or ""
    raw = str(payload.get("verdict") or "unverified")
    verdict = raw if raw in VERDICTS else "unverified"
    evidence = _clip(payload.get("evidence"), 8000)
    summary = _clip(payload.get("summary") or evidence, 2000)
    found = board.set_verdict(
        finding_id, verdict, note=evidence, verify_run_id=str(task.get("handle") or "")
    )
    if found is None:
        return {"success": False, "error": "the finding is no longer on the Grid"}
    if board.handoff_for(task["id"]) is None:
        board.write_handoff(
            task,
            status="done" if verdict != "unverified" else "partial",
            summary=f"Verdict {verdict.replace('_', ' ')}: {summary}",
            tried=[_clip(evidence, 1500)],
            next_steps=[],
            blocker=None,
            source="worker",
        )
    board.add_event(
        task["run_id"],
        actor="verifier",
        kind="verify",
        summary=f"{found['title']}: {verdict.replace('_', ' ')}",
        detail={"finding_id": finding_id, "evidence": evidence, "on_demand": True},
    )
    return {"success": True, "finding_id": finding_id, "verdict": verdict}


# -- auto handoff -----------------------------------------------------------------------


def transcript_text(run_dir: Path, agent_id: str | None = None) -> str:
    """A worker's whole conversation as plain text (what it said, every tool call).

    ``agent_id``: only that agent's events (a pool Striker in a mission session).
    """
    try:
        state = build_run_state(run_dir)
    except Exception:
        logger.exception("cannot read the transcript of %s", run_dir)
        return ""
    lines: list[str] = []
    for event in state.get("events", []):
        if agent_id and event.get("agent_id") != agent_id:
            continue
        data = event.get("data") or {}
        stamp = event.get("timestamp") or ""
        if event.get("type") == "chat":
            lines.append(f"[{stamp}] {data.get('role')}: {data.get('content') or ''}")
        elif event.get("type") == "tool":
            args = json.dumps(data.get("args") or {}, ensure_ascii=False, default=str)
            lines.append(f"[{stamp}] tool {data.get('tool_name')} {args}")
            if data.get("result") is not None:
                result = data["result"]
                text = result if isinstance(result, str) else json.dumps(result, default=str)
                lines.append(f"    -> {text}")
    text = "\n".join(lines)
    return text[-TRANSCRIPT_CHARS:]


def auto_handoff(
    run: dict[str, Any],
    code: int,
    run_dir: Path | None,
    workdir: Path,
    *,
    stopped_by_planner: bool = False,
) -> dict[str, Any]:
    """The handoff of a worker that stopped without writing one."""
    said: list[str] = []
    tools: list[str] = []
    if run_dir is not None:
        with contextlib.suppress(Exception):
            for event in build_run_state(run_dir).get("events", []):
                data = event.get("data") or {}
                if event.get("type") == "chat" and data.get("role") == "assistant":
                    if str(data.get("content") or "").strip():
                        said.append(str(data["content"]))
                elif event.get("type") == "tool":
                    args = json.dumps(data.get("args") or {}, ensure_ascii=False, default=str)
                    tools.append(f"{data.get('tool_name')} {_clip(args, 160)}")
    last = _clip(said[-1], 1500) if said else "The worker left no notes."
    if run["status"] == "stopping":
        status, why = "partial", "The run was stopped by the operator."
    elif stopped_by_planner:
        status, why = "partial", "The planner stopped the worker: the stop condition was met."
    elif code in (0, 2):
        status, why = "partial", "The worker used up its turn budget without a handoff."
    else:
        status, why = "blocked", f"The worker exited with code {code}."
    blocker = None
    if status == "blocked":
        blocker = _clip(log_tail(workdir, 8) or why, 1000)
    return {
        "status": status,
        "summary": f"{why} Its last notes: {last}",
        "tried": tools[-8:],
        "next_steps": [],
        "blocker": blocker,
    }


__all__ = [
    "LEGACY_BLACKBOARD_ENV",
    "MODES",
    "NEW_RUN_MODES",
    "Missions",
    "PlannedTask",
    "Planner",
    "RulePlanner",
    "apply_worker_write",
    "internal_url",
    "task_brief",
    "verify_finding_of",
]
