"""Blackboard mode: run a target as tasks on a shared board, one Strix worker per task.

A blackboard run ("mission") never starts one big engine process. Instead:

1. ``start`` seeds the board through the planner (a recon task to begin with).
2. ``tick`` (every poll, from ``app.sync_runs``) watches the workers: findings a
   worker files reach the board and the run's findings cache while it works; when
   a worker ends, its logs are indexed as artifacts, a handoff is made if the worker
   left none, and the planner reads the handoff and adds the next tasks.
3. Ready tasks (prerequisites met) start as workers, up to ``max_workers`` at once.
4. The run ends when no task is open or the run's turn / USD budget is used up.

Each worker is an ordinary engine run in ``<data>/runs/<run>/workers/<task>/``,
started by the same launcher as classic runs, with the Blackboard environment
(``strix/tools/blackboard``) that switches the engine to worker mode.

The planner is pluggable (``Planner`` protocol). STEP 7A ships ``RulePlanner``:
fixed rules (continue a partial task from its handoff, turn next-step suggestions
into tasks, stop on blocked). STEP 7B replaces it with an LLM planner that starts
a fresh session on every wake and checkpoints with Main.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from senko.api.board import Board, norm_severity, vuln_class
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
MODES = ("strix", "blackboard")

# Budgets (STEP 7A defaults; 7B/7C make them settings and let Main extend them).
TASK_TURNS = 60  # turn budget of one worker
MISSION_TURN_FACTOR = 4  # a mission may use run-level turns x this across all workers
MAX_TASKS = 20  # tasks per mission, whatever the budget
MAX_CHAIN = 3  # a partial task continued at most this many times in a row
MAX_FOLLOW_UPS = 4  # next-step suggestions turned into tasks per handoff
TRANSCRIPT_CHARS = 400_000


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


def task_brief(board: Board, run: dict[str, Any], task: dict[str, Any]) -> str:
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
    brief = board.brief(run["id"])
    if brief:
        lines += ["", "## The Blackboard so far", brief]
    return "\n".join(lines) + "\n"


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
    ) -> None:
        """``context(run)`` gives what a worker spec needs, read fresh from the store:
        ``target``, ``llm`` (profile), ``tenant``, ``auth`` (with secrets) and ``source``
        (whitebox folder or None); None when the run can no longer start workers."""
        self.store = store
        self.board = Board(store)
        self.data = data
        self.launcher = launcher
        self.context_for = context
        self.planner: Planner = planner or RulePlanner()
        # Adds the run-wide extras (skills env) to every worker spec.
        self.spec_extras = spec_extras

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
        """Seed the board and start the first workers; returns the updated run."""
        self.run_workdir(run["id"]).mkdir(parents=True, exist_ok=True)
        for planned in self.planner.seed(run, target):
            self._add(run, planned, created_by="planner")
        self.store.update_run(run["id"], handle="board", status="running", started_at=now())
        current = self.store.get_run(run["id"]) or run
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
            turn_budget=TASK_TURNS,
            created_by=created_by,
            parent_id=planned.parent_id,
            from_handoff_id=planned.from_handoff_id,
        )

    def add_operator_task(self, run: dict[str, Any], planned: PlannedTask) -> dict[str, Any]:
        """A task the operator put on the board by hand (7A: the operator can plan too)."""
        return self._add(run, planned, created_by="operator")

    # -- budget ---------------------------------------------------------------------

    def turns_left(self, run: dict[str, Any], target: dict[str, Any]) -> int | None:
        total = mission_turns(target.get("run_level", ""))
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
        if ctx is None or run["status"] != "running":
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

    def _ingest_reports(self, run: dict[str, Any], task: dict[str, Any], run_dir: Path) -> None:
        """Findings the worker filed with Strix's report tool -> the board (once each)."""
        known = {
            ref
            for f in self.board.findings(run["id"])
            for ref in str(f.get("report_ref") or "").split()
        }
        for vuln in read_vulnerabilities(run_dir):
            if not isinstance(vuln, dict) or vuln.get("id") is None:
                continue
            ref = f"{task['id']}:{vuln['id']}"
            if ref in known:
                continue
            self.board.add_finding(
                run["id"],
                task["id"],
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
                **auto_handoff(run, code, run_dir, self.worker_workdir(run["id"], task["id"])),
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
        if run["status"] == "running":
            for planned in self.planner.on_handoff(run, task, handoff, self.board):
                if len(self.board.tasks(run["id"])) >= MAX_TASKS:
                    break
                self._add(run, planned, created_by="planner")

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
        if not stopping:
            for task in self.board.dead_tasks(run["id"]):
                self.board.update_task(
                    task["id"], status="cancelled", note="a prerequisite was blocked or cancelled"
                )
            self.dispatch(run)
        tasks = self.board.tasks(run["id"])
        findings = self.run_findings(run["id"])
        if findings != run["findings"]:
            updates["findings"] = findings
        cost = round(sum(float(t["cost_usd"] or 0) for t in tasks) + self._live_cost(run, tasks), 6)
        if cost != (run.get("cost_usd") or 0):
            updates["cost_usd"] = cost
        if any(t["status"] == "in_progress" for t in tasks):
            return updates
        pending = [t for t in tasks if t["status"] == "pending"]
        if pending and not stopping:
            ctx = self.context_for(run)
            left = self.turns_left(run, ctx["target"]) if ctx else 0
            usd = self.usd_left(run)
            out_of_budget = (left is not None and left < 5) or (usd is not None and usd <= 0)
            if not out_of_budget and self.board.ready_tasks(run["id"]):
                return updates  # dispatch starts them on the next tick
            note = "the run's budget is used up" if out_of_budget else "never became ready"
        else:
            note = "the run was stopped"
        for task in pending:
            self.board.update_task(task["id"], status="cancelled", note=note)
        updates.update(status="stopped" if stopping else "completed", ended_at=now(), exit_code=0)
        return updates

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


def apply_worker_write(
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
    return {"success": False, "error": f"unknown write {kind}"}


# -- auto handoff -----------------------------------------------------------------------


def transcript_text(run_dir: Path) -> str:
    """A worker's whole conversation as plain text (what it said, every tool call)."""
    try:
        state = build_run_state(run_dir)
    except Exception:
        logger.exception("cannot read the transcript of %s", run_dir)
        return ""
    lines: list[str] = []
    for event in state.get("events", []):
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
    "MODES",
    "Missions",
    "PlannedTask",
    "Planner",
    "RulePlanner",
    "apply_worker_write",
    "internal_url",
    "task_brief",
]
