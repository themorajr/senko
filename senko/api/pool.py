"""Striker pool (v0.9.0d): Cortex queues tasks on the Grid, the engine runs them.

In a mission run with ``spawn_mode = pool`` Cortex no longer calls ``create_agent``.
It queues tasks (``queue_tasks``, at most four per call) and the engine's
dispatcher (``strix/tools/blackboard/pool.py``) starts one Striker per task as soon
as a worker slot is free. The Language model decides *what* to work on, the code
decides *when* a Striker starts.

A pool task is an ordinary ``bb_tasks`` row of the mission run whose ``parent_id``
is the run's session task. Its life:

``pending`` -> claimed by the engine (``in_progress``, ``claimed_at``) -> the
Striker's heartbeats keep ``heartbeat_at`` fresh -> the Striker's Relay closes it
(``done`` / ``partial`` / ``blocked``). A claim without a heartbeat for
``STALE_SECONDS`` goes back to ``pending`` (``attempts`` + 1); after
``MAX_ATTEMPTS`` requeues it is ``blocked``. Tasks that change data on the target
(``mutating``) run one at a time per host (host lease); read-only tasks never wait.

Everything here runs in the API process; the engine reaches it through the worker
routes ``/api/worker/<session task>/pool/...`` with the session task's token.
"""

from __future__ import annotations

import contextlib
import json
import re
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from senko.api.board import ROLES, _clip, _strings, now
from strix.core.safe_url import split_url


if TYPE_CHECKING:
    from senko.api.board import Board


POOL_MODE = "pool"
CORTEX_MODE = "cortex"
SPAWN_MODES = (POOL_MODE, CORTEX_MODE)
DEFAULT_STRIKER_TURNS = 60
DEFAULT_STRIKER_MINUTES = 20
MAX_PER_CALL = 4  # tasks Cortex may queue in one call
MAX_POOL_TASKS = 150  # per run, whatever Cortex asks for
MAX_TURN_FACTOR = 2  # a task may ask for at most 2x the target's Striker turns
STALE_SECONDS = 180  # a claim without a heartbeat this long goes back to the queue
MAX_ATTEMPTS = 2  # requeues before a task is blocked
RETRY_SECONDS = (60, 300)  # backoff after a provider error (1st, 2nd)
LOOP_DECISION_SECONDS = 1800
REQUEUE_OPTION = "Requeue the task"
LEAVE_OPTION = "Leave it blocked"
POOL_CREATORS = ("cortex", "operator")
_WORD = re.compile(r"[a-z0-9]+")
_URL = re.compile(r"https?://[^\s'\"<>)]+", re.IGNORECASE)


def _ts(value: Any) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)


def norm_title(text: Any) -> str:
    return " ".join(_WORD.findall(str(text or "").lower()))


def task_host(host: Any, objective: Any = "") -> str:
    """The host a task works on: given, else the first URL in its objective."""
    text = str(host or "").strip()
    if not text:
        match = _URL.search(str(objective or ""))
        text = match.group(0) if match else ""
    if not text:
        return ""
    parts = split_url(text if "://" in text else f"//{text}")
    return (parts.hostname or "").lower()[:200]


def is_pool_task(task: dict[str, Any], session_id: str) -> bool:
    return task.get("parent_id") == session_id and task.get("created_by") in POOL_CREATORS


class Pool:
    """The queue of one store's mission runs."""

    def __init__(self, board: Board) -> None:
        self.board = board
        self.db = board.db

    # -- reads ---------------------------------------------------------------------

    def tasks(self, run_id: str, session_id: str) -> list[dict[str, Any]]:
        return [t for t in self.board.tasks(run_id) if is_pool_task(t, session_id)]

    def ready(self, run_id: str, session_id: str) -> list[dict[str, Any]]:
        """Pending tasks that may start now, best first.

        Prerequisites must have ended (done/partial), a retry backoff must be over,
        and a mutating task waits while another mutating task holds its host.
        """
        tasks = self.tasks(run_id, session_id)
        status = {t["id"]: t["status"] for t in tasks}
        leased = {
            t["host"] for t in tasks if t["status"] == "in_progress" and t["mutating"] and t["host"]
        }
        current = datetime.now(UTC)
        out = []
        for task in tasks:
            if task["status"] != "pending":
                continue
            if not all(status.get(p) in ("done", "partial") for p in task["prerequisites"]):
                continue
            wait = _ts(task.get("retry_after"))
            if wait is not None and wait > current:
                continue
            if task["mutating"] and task["host"] and task["host"] in leased:
                continue
            out.append(task)
        return sorted(out, key=lambda t: (-int(t["priority"]), t["created_at"]))

    def dead(self, run_id: str, session_id: str) -> list[dict[str, Any]]:
        """Pending tasks whose prerequisite was blocked or cancelled: they never start."""
        tasks = self.tasks(run_id, session_id)
        status = {t["id"]: t["status"] for t in tasks}
        return [
            t
            for t in tasks
            if t["status"] == "pending"
            and any(
                status.get(p, "cancelled") in ("blocked", "cancelled") for p in t["prerequisites"]
            )
        ]

    def snapshot(self, run_id: str, session_id: str, *, slots: int = 0) -> dict[str, Any]:
        tasks = self.tasks(run_id, session_id)
        ready = {t["id"] for t in self.ready(run_id, session_id)}
        counts: dict[str, int] = {"ready": len(ready)}
        for task in tasks:
            counts[task["status"]] = counts.get(task["status"], 0) + 1
        rows = []
        for task in tasks:
            handoff = (
                self.board.handoff_for(task["id"])
                if task["status"] not in ("pending", "in_progress")
                else None
            )
            rows.append(
                {
                    "id": task["id"],
                    "title": task["title"],
                    "role": task["role"],
                    "status": task["status"],
                    "ready": task["id"] in ready,
                    "priority": task["priority"],
                    "prerequisites": task["prerequisites"],
                    "mutating": task["mutating"],
                    "host": task["host"],
                    "turn_budget": task["turn_budget"],
                    "turns_used": task["turns_used"],
                    "attempts": task["attempts"],
                    "agent_id": task["agent_id"],
                    "created_by": task["created_by"],
                    "created_at": task["created_at"],
                    "claimed_at": task["claimed_at"],
                    "heartbeat_at": task["heartbeat_at"],
                    "ended_at": task["ended_at"],
                    "note": task["note"],
                    "relay": (
                        {"status": handoff["status"], "summary": _clip(handoff["summary"], 600)}
                        if handoff
                        else None
                    ),
                }
            )
        return {
            "counts": counts,
            "running": counts.get("in_progress", 0),
            "slots": slots,
            "tasks": rows,
        }

    # -- writes from Cortex / the operator ---------------------------------------------

    def _hypothesis_gate(
        self, run_id: str, title: str, item: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, str]:
        """v0.9.0g: a task that re-tests a closed hypothesis needs new evidence.

        Returns the hypothesis the task tests (if any) and a reason to refuse it ("" = ok).
        A task names its hypothesis by id, or matches one by title.
        """
        ledger = self.board.hypotheses(run_id)
        wanted = str(item.get("hypothesis") or "").strip()
        hyp = next((h for h in ledger if wanted and h["id"] == wanted), None)
        if hyp is None:
            keys = {self.board.hypothesis_key(title), self.board.hypothesis_key(wanted)} - {""}
            hyp = next((h for h in ledger if h["hkey"] in keys), None)
        if wanted and hyp is None and wanted.startswith("hyp_"):
            return None, f"unknown hypothesis {wanted!r}"
        if hyp is None or hyp["status"] not in ("refuted", "abandoned"):
            return hyp, ""
        evidence = _clip(item.get("new_evidence"), 2000)
        if not evidence:
            return hyp, (
                f"hypothesis {hyp['id']} '{hyp['title']}' was {hyp['status']} "
                f"({_clip(hyp['reason'], 300)}); pass new_evidence to test it again"
            )
        self.board.reopen_hypothesis(hyp["id"], evidence)
        return hyp, ""

    def queue(  # noqa: PLR0912, PLR0915
        self,
        run_id: str,
        session_id: str,
        items: list[dict[str, Any]],
        *,
        created_by: str = "cortex",
        striker_turns: int = DEFAULT_STRIKER_TURNS,
        limit: int = MAX_PER_CALL,
    ) -> dict[str, Any]:
        """Add tasks; refuse duplicates of open or finished tasks and over-limit calls.

        ``prerequisites`` may name task ids or the titles of earlier items of the
        same call (a chain such as "log in" -> "walk the order flow").
        """
        existing = self.tasks(run_id, session_id)
        by_title = {norm_title(t["title"]): t for t in existing if t["status"] != "cancelled"}
        known = {t["id"] for t in existing}
        accepted: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []
        batch: dict[str, str] = {}
        cap = max(10, int(striker_turns) * MAX_TURN_FACTOR)
        for index, item in enumerate(items):
            title = _clip(item.get("title"), 200)
            objective = _clip(item.get("objective"))
            if index >= limit:
                rejected.append({"title": title, "reason": f"at most {limit} tasks per call"})
                continue
            if not title or not objective:
                rejected.append({"title": title, "reason": "give a title and an objective"})
                continue
            if len(existing) + len(accepted) >= MAX_POOL_TASKS:
                rejected.append({"title": title, "reason": f"the run has {MAX_POOL_TASKS} tasks"})
                continue
            hyp, why = self._hypothesis_gate(run_id, title, item)
            if why:
                rejected.append({"title": title, "reason": why})
                continue
            key = norm_title(title)
            twin = by_title.get(key)
            if twin is not None:
                rejected.append(
                    {
                        "title": title,
                        "reason": f"duplicate of {twin['id']} ({twin['status']}); "
                        "queue a follow-up with a different title that says what is new",
                    }
                )
                continue
            prereqs: list[str] = []
            bad = ""
            for ref in _strings(item.get("prerequisites"), 8):
                if ref in known:
                    prereqs.append(ref)
                elif norm_title(ref) in batch:
                    prereqs.append(batch[norm_title(ref)])
                elif norm_title(ref) in by_title:
                    prereqs.append(by_title[norm_title(ref)]["id"])
                else:
                    bad = ref
                    break
            if bad:
                rejected.append({"title": title, "reason": f"unknown prerequisite {bad!r}"})
                continue
            role = str(item.get("role") or "general")
            try:
                turns = int(item.get("turns") or striker_turns)
            except (TypeError, ValueError):
                turns = striker_turns
            task = self.board.add_task(
                run_id,
                title=title,
                objective=objective,
                role=role if role in ROLES else "general",
                prerequisites=prereqs,
                priority=max(0, min(int(item.get("priority") or 50), 100)),
                turn_budget=max(10, min(turns, cap)),
                created_by=created_by,
                parent_id=session_id,
            )
            skills = [s for s in _strings(item.get("skills"), 5) if re.fullmatch(r"[\w./-]+", s)]
            self.board.update_task(
                task["id"],
                mutating=int(bool(item.get("mutating"))),
                host=task_host(item.get("host"), objective),
                skills=json.dumps(skills),
            )
            if hyp is not None:
                self.board.link_hypothesis(hyp["id"], task["id"])
            by_title[key] = task
            batch[key] = task["id"]
            known.add(task["id"])
            accepted.append({"id": task["id"], "title": title, "prerequisites": prereqs})
        return {
            "success": bool(accepted) or not rejected,
            "accepted": accepted,
            "rejected": rejected,
        }

    def cancel(self, run_id: str, session_id: str, task_ids: list[str], reason: str) -> list[str]:
        """Cancel pending tasks; running ones are flagged and stopped by the engine."""
        done: list[str] = []
        for task in self.tasks(run_id, session_id):
            if task["id"] not in task_ids:
                continue
            note = _clip(f"cancelled: {reason}" if reason else "cancelled", 500)
            if task["status"] == "pending":
                self.board.update_task(task["id"], status="cancelled", note=note, ended_at=now())
                done.append(task["id"])
            elif task["status"] == "in_progress":
                # The next heartbeat answers "cancel"; the engine stops the Striker.
                self.board.update_task(task["id"], status="cancelled", note=note)
                done.append(task["id"])
        return done

    def set_priority(self, task_id: str, priority: int) -> None:
        self.board.update_task(task_id, priority=max(0, min(int(priority), 100)))

    # -- the engine's side -------------------------------------------------------------

    def claim(self, run_id: str, session_id: str) -> dict[str, Any] | None:
        """Take the best ready task for a new Striker (None when nothing is ready)."""
        for task in self.ready(run_id, session_id):
            stamp = now()
            changed = self.db.execute(
                "UPDATE bb_tasks SET status = 'in_progress', claimed_at = ?, heartbeat_at = ?,"
                " started_at = coalesce(started_at, ?), agent_id = '', ended_at = NULL"
                " WHERE id = ? AND status = 'pending'",
                (stamp, stamp, stamp, task["id"]),
            )
            if changed:
                return self.board.get_task(task["id"])
        return None

    def heartbeat(self, run_id: str, session_id: str, items: list[dict[str, Any]]) -> list[str]:
        """Refresh running claims; returns the task ids whose Striker should stop."""
        tasks = {t["id"]: t for t in self.tasks(run_id, session_id)}
        stop: list[str] = []
        stamp = now()
        for item in items[:50]:
            task = tasks.get(str(item.get("task_id") or ""))
            if task is None:
                continue
            if task["status"] != "in_progress":
                stop.append(task["id"])
                continue
            fields: dict[str, Any] = {"heartbeat_at": stamp}
            agent_id = str(item.get("agent_id") or "")[:40]
            if agent_id:
                fields["agent_id"] = agent_id
            with contextlib.suppress(TypeError, ValueError):
                fields["turns_used"] = max(0, int(item.get("turns") or 0))
            self.board.update_task(task["id"], **fields)
        return stop

    def relay(
        self, run_id: str, session_id: str, task_id: str, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """A Striker ended: write its Relay and close the task.

        ``source`` is ``worker`` when the Striker called agent_finish, ``auto`` when
        the engine wrote it (cap reached, stopped, crashed). A cancelled task stays
        cancelled but keeps the Relay.
        """
        task = next((t for t in self.tasks(run_id, session_id) if t["id"] == task_id), None)
        if task is None:
            return {"success": False, "error": "not a task of this run's queue"}
        if task["status"] in ("done", "partial", "blocked"):
            return {"success": True, "status": task["status"], "already": True}
        source = "worker" if payload.get("source") == "worker" else "auto"
        status = str(payload.get("status") or "partial")
        handoff = self.board.write_handoff(
            task,
            status=status,
            summary=str(payload.get("summary") or ""),
            tried=payload.get("tried"),
            next_steps=payload.get("next_steps"),
            blocker=payload.get("blocker"),
            source=source,
        )
        fields: dict[str, Any] = {"ended_at": now()}
        if task["status"] != "cancelled":
            fields["status"] = handoff["status"]
        with contextlib.suppress(TypeError, ValueError):
            fields["turns_used"] = max(int(task["turns_used"] or 0), int(payload.get("turns") or 0))
        self.board.update_task(task_id, **fields)
        return {"success": True, "handoff_id": handoff["id"], "status": handoff["status"]}

    def release(
        self,
        run_id: str,
        session_id: str,
        task_id: str,
        reason: str,
        *,
        provider_error: bool = False,
    ) -> dict[str, Any]:
        """A claim ended without a Relay: back to the queue, or blocked after retries."""
        task = next((t for t in self.tasks(run_id, session_id) if t["id"] == task_id), None)
        if task is None or task["status"] != "in_progress":
            return {"success": False, "error": "the task is not running"}
        return self._requeue(task, reason, provider_error=provider_error)

    def _requeue(
        self, task: dict[str, Any], reason: str, *, provider_error: bool = False
    ) -> dict[str, Any]:
        attempts = int(task["attempts"] or 0) + 1
        if attempts > MAX_ATTEMPTS:
            self.board.write_handoff(
                task,
                status="blocked",
                summary=f"Stopped after {attempts} tries: {reason}",
                blocker=_clip(reason, 1000),
                source="auto",
            )
            self.board.update_task(
                task["id"], status="blocked", attempts=attempts, ended_at=now(), agent_id=""
            )
            return {"success": True, "status": "blocked"}
        wait = None
        if provider_error:
            seconds = RETRY_SECONDS[min(attempts, len(RETRY_SECONDS)) - 1]
            wait = (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat(timespec="seconds")
        self.board.update_task(
            task["id"],
            status="pending",
            attempts=attempts,
            agent_id="",
            claimed_at=None,
            heartbeat_at=None,
            retry_after=wait,
            note=_clip(f"requeued: {reason}", 500),
        )
        return {"success": True, "status": "pending", "retry_after": wait}

    def sweep(self, run_id: str, session_id: str) -> list[str]:
        """Claims whose Striker went quiet go back to the queue (from the poll loop)."""
        limit = datetime.now(UTC) - timedelta(seconds=STALE_SECONDS)
        moved: list[str] = []
        for task in self.tasks(run_id, session_id):
            if task["status"] != "in_progress":
                continue
            seen = _ts(task.get("heartbeat_at")) or _ts(task.get("claimed_at"))
            if seen is not None and seen < limit:
                self._requeue(task, f"no heartbeat for {STALE_SECONDS // 60} minutes")
                moved.append(task["id"])
        for task in self.dead(run_id, session_id):
            self.board.update_task(
                task["id"],
                status="cancelled",
                note="a prerequisite was blocked or cancelled",
                ended_at=now(),
            )
            moved.append(task["id"])
        return moved

    def close(self, run_id: str, session_id: str, why: str) -> None:
        """The run ended: nothing is left running or waiting."""
        for task in self.tasks(run_id, session_id):
            if task["status"] == "pending":
                self.board.update_task(
                    task["id"], status="cancelled", note=_clip(why, 500), ended_at=now()
                )
            elif task["status"] == "in_progress":
                self.board.write_handoff(
                    task, status="partial", summary=f"Ended with the run: {why}", source="auto"
                )
                self.board.update_task(task["id"], status="partial", ended_at=now())


def queue_brief(board: Board, run: dict[str, Any], task: dict[str, Any], orders: list[str]) -> str:
    """The Markdown a pool Striker gets as its task (the engine adds the rules)."""
    lines = [
        f"Grid task {task['id']} — role: {task['role']}",
        f"Title: {task['title']}",
        "",
        "Objective:",
        str(task["objective"]).strip(),
    ]
    if task.get("host"):
        mode = "changes data" if task.get("mutating") else "read-only"
        lines.append(f"Host: {task['host']} ({mode})")
    if task.get("attempts"):
        lines += ["", f"Earlier tries of this task ended without a Relay ({task['note']})."]
    prereqs = [board.handoff_for(p) for p in task.get("prerequisites") or []]
    relays = [h for h in prereqs if h is not None]
    if relays:
        lines += ["", "## Relays this task builds on"]
        for relay in relays:
            lines.append(
                f"- {relay['task_id']} ({relay['status']}): {_clip(relay['summary'], 1500)}"
            )
            lines += [f"    next: {n}" for n in relay["next_steps"][:5]]
    others = [
        t
        for t in board.tasks(run["id"])
        if t["status"] == "in_progress" and t["id"] != task["id"] and t.get("parent_id")
    ]
    if others:
        lines += ["", "## Other Strikers are working on (do not repeat)"]
        lines += [f"- {t['title']}" + (f" ({t['host']})" if t.get("host") else "") for t in others]
    # v0.9.0g: a scoped brief. Facts about this task's host, plus the 5 newest;
    # the rest of the Grid (and other Strikers' transcripts) via search_blackboard.
    facts = board.facts(run["id"])
    host = str(task.get("host") or "")
    near = [f for f in facts if host and host in str(f["value"]).lower()][-10:]
    rest = [f for f in facts if f not in near][-5:]
    picked = near + rest
    if picked:
        lines += ["", "## Known facts (search_blackboard for more)"]
        lines += [f"- [{f['kind']}] {_clip(f['value'], 300)}" for f in picked]
        if len(facts) > len(picked):
            lines.append(
                f"- … {len(facts) - len(picked)} more on the Grid. search_blackboard also "
                "searches what other Strikers did (their transcripts)."
            )
    if orders:
        lines += ["", "## Orders from Nexus and the operator (follow them)"]
        lines += [f"- {o}" for o in orders]
    return "\n".join(lines) + "\n"


__all__ = [
    "CORTEX_MODE",
    "LEAVE_OPTION",
    "LOOP_DECISION_SECONDS",
    "MAX_PER_CALL",
    "POOL_MODE",
    "REQUEUE_OPTION",
    "SPAWN_MODES",
    "Pool",
    "is_pool_task",
    "queue_brief",
    "task_host",
]
