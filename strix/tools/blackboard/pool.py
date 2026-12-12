"""Striker pool (v0.9.0d): the engine starts Strikers from the Grid's task queue.

With ``SENKO_SPAWN_MODE=pool`` in a mission run, Cortex (the Planner) does not spawn
workers. It queues tasks on the Grid with ``queue_tasks`` and the ``Dispatcher``
here starts one Striker per task whenever a worker slot is free:

* every ``TICK_S`` it reads the queue, claims the best ready task from the Senko API
  and spawns a Striker for it through the runner's own ``spawn_child_agent``, with
  Cortex as its parent (its agent_finish report still lands in Cortex's inbox);
* each Striker has a turn cap and a time cap. Near either cap it is told to wrap up;
  past it (plus a short grace) it is stopped and the engine writes its Relay;
* claims are kept alive with heartbeats; a task whose Striker vanished goes back to
  the queue on the API side;
* a loop guard watches each Striker's tool calls (the same failing call, the same
  call over and over, the same answer to every probe): a warning first, then the
  Striker is stopped and the task is blocked for the operator to decide;
* Cortex is woken with a short digest (debounced) when Relays or findings arrive or
  the queue runs dry, instead of waiting on every worker itself.

The single Strix session stays: Strikers share the sandbox, proxy and logged-in
browser like before.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from agents import RunContextWrapper, function_tool
from pydantic import BaseModel, Field

from strix.report.state import get_global_report_state
from strix.skills import validate_requested_skills
from strix.tools.blackboard.client import POOL_TASK, get, post, worker_env


if TYPE_CHECKING:
    from agents import Tool


logger = logging.getLogger(__name__)

SPAWN_MODE_ENV = "SENKO_SPAWN_MODE"
TURNS_ENV = "SENKO_STRIKER_TURNS"
MINUTES_ENV = "SENKO_STRIKER_MINUTES"
POOL_MODE = "pool"
DEFAULT_TURNS = 60
DEFAULT_MINUTES = 20
TICK_S = 2.0
HEARTBEAT_S = 30.0
DIGEST_DEBOUNCE_S = 5.0
DIGEST_HEARTBEAT_S = 600.0
WRAP_AT = 0.85  # share of a cap at which a Striker is told to wrap up
GRACE_TURNS = 5
GRACE_S = 120.0
MAX_QUEUE = 4  # tasks per queue_tasks call (the API enforces it too)
# Loop guard: identical failing calls, identical calls, identical answers in a row.
LOOP_FAILS = 3
LOOP_REPEATS = 5
LOOP_WINDOW = 12
LOOP_SAME_ANSWER = 8
_TERMINAL = frozenset({"completed", "stopped", "crashed", "failed"})
_PROVIDER_ERROR = re.compile(
    r"rate.?limit|overloaded|provider|503|502|529|timeout|timed out|connection|credit",
    re.IGNORECASE,
)
_FAILED = re.compile(r'"success":\s*false|"error":\s*"|\btraceback\b|\berror:', re.IGNORECASE)

POOL_PLANNER_RULES = """\
# Striker pool: how you run the workers

You do not spawn workers. You QUEUE tasks on the Grid and Senko starts a worker
(Striker) for each one as soon as one of the {workers} worker slots is free.
- queue_tasks: at most 4 tasks per call. Each task is ONE focused objective a worker
  can finish in about {turns} turns / {minutes} minutes: the endpoint or feature, what
  to test, what success looks like, and what is already known. Long chains (log in,
  then walk the order flow, then test IDOR on it) are separate tasks linked with
  prerequisites, never one huge task. Mark tasks that change data on the target
  (create, update, delete, submit forms) as mutating; those run one at a time per host.
- Give each task 1-3 skills from <available_skills> (exact category/name, e.g.
  vulnerabilities/idor) so its Striker starts with the right playbook.
- Queue the first tasks at once (recon/mapping first), then keep the queue stocked:
  Senko fills free slots by priority without asking you.
- Then wait with wait_for_agents. You are woken when a worker reports, when a Grid
  digest arrives (new Relays, findings, an empty queue) or when Main writes.
- Read each report and digest, then queue follow-ups for strong leads, cancel tasks
  that are no longer worth it (cancel_tasks) and check the queue with list_queue.
- When the queue is empty, no worker is running and nothing worth testing is left,
  report to Main with agent_finish.
"""

POOL_WORKER_RULES = """\
# Striker pool: your limits

You were started for ONE Grid task. Do only that task.
- Your cap is {turns} turns and {minutes} minutes. When you are told to wrap up, stop
  testing: record facts and coverage, then agent_finish. Past the cap you are stopped
  and your work may be lost.
- In agent_finish write what you did and found (result_summary), what you tried that
  failed, and next steps for a follow-up task (open_items / final_recommendations).
  That is your Relay: the next worker starts from it.
- search_blackboard finds Grid facts, findings and what other Strikers did (their
  transcripts): look there before re-testing something.
- If you keep failing at the same thing, stop and say what blocks you (agent_finish
  with success false) instead of retrying.
"""

WRAP_NOTE = (
    "[Striker pool] You are at {used} of your {cap}. Wrap up now: record facts and "
    "coverage for what you tested, then call agent_finish with your Relay (summary, what "
    "failed, next steps). Do not start anything new."
)
LOOP_WARN = (
    "[Loop guard] You are repeating yourself: {why}. Stop this approach. Try something "
    "different, or call agent_finish with success false and say what blocks you. If it "
    "happens again you will be stopped."
)


def pool_enabled() -> bool:
    return os.environ.get(SPAWN_MODE_ENV, "").strip().lower() == POOL_MODE


def _env_int(name: str, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(int(os.environ.get(name) or default), high))
    except ValueError:
        return default


def striker_turns() -> int:
    return _env_int(TURNS_ENV, DEFAULT_TURNS, 10, 300)


def striker_minutes() -> int:
    return _env_int(MINUTES_ENV, DEFAULT_MINUTES, 3, 120)


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()[:16]


@dataclass
class Striker:
    task_id: str
    agent_id: str
    title: str
    turn_cap: int
    started: float = field(default_factory=time.monotonic)
    turns: int = 0
    wrapped: bool = False
    stopping: str = ""  # why the engine stops it (cap, cancelled, loop)
    relayed: bool = False
    calls: list[tuple[str, str, bool, str]] = field(default_factory=list)
    loop_warned: bool = False
    loop_reason: str = ""


class Dispatcher:
    """Starts and watches pool Strikers for one mission session."""

    def __init__(self, policy: Any, *, workers: int, turns: int, minutes: int) -> None:
        self.policy = policy
        self.workers = workers
        self.turns = turns
        self.seconds = minutes * 60.0
        self.minutes = minutes
        self.root_ctx: dict[str, Any] | None = None
        self.strikers: dict[str, Striker] = {}  # agent id -> Striker
        self._task: asyncio.Task[None] | None = None
        self._side: set[asyncio.Task[Any]] = set()
        self._adopted = False
        self._last_beat = 0.0
        self._counts: dict[str, int] = {}
        # digest state
        self._relays: list[str] = []
        self._notes: list[str] = []
        self._digest_at: float | None = None
        self._last_digest = time.monotonic()
        self._changed = False
        self._idle_told = False
        self._findings_seen = -1

    # -- lifecycle ----------------------------------------------------------------------

    def attach(self, root_ctx: dict[str, Any]) -> None:
        if worker_env() is None:
            logger.warning("Striker pool needs the Blackboard; staying idle")
            return
        self.root_ctx = root_ctx
        self._task = asyncio.create_task(self._loop(), name="senko-striker-pool")

    def close(self) -> None:
        if self._task is not None:
            self._task.cancel()
        for task in list(self._side):
            task.cancel()

    def _spawn_side(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._side.add(task)
        task.add_done_callback(self._side.discard)

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(TICK_S)
            try:
                if await self.tick():
                    return
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Striker pool tick failed")

    # -- one tick -------------------------------------------------------------------------

    async def tick(self) -> bool:
        """One pass; True when the session is over and the loop should end."""
        ctx = self.root_ctx or {}
        coordinator = ctx.get("coordinator")
        if coordinator is None:
            return True
        if coordinator.is_shutting_down:
            return True
        root_id = ctx.get("agent_id")
        async with coordinator._lock:
            if coordinator.statuses.get(root_id) in _TERMINAL:
                return True
        if not self._adopted:
            await self._adopt(coordinator)
        await self._reconcile(coordinator)
        await self._enforce_time(coordinator)
        now = time.monotonic()
        if now - self._last_beat >= HEARTBEAT_S:
            self._last_beat = now
            await self._heartbeat(coordinator)
        snap = await get("pool")
        if snap.get("success") is False:
            return False
        self._note_counts(snap)
        planner = await self._planner(coordinator)
        paused = coordinator.operator_paused or coordinator.budget_paused
        if planner is not None and not paused:
            await self._fill(coordinator, planner, snap)
        await self._maybe_digest(coordinator, planner, snap)
        return False

    async def _planner(self, coordinator: Any) -> str | None:
        async with coordinator._lock:
            active = self.policy._active(coordinator, "planner")
        return active[0] if active else None

    async def _busy(self, coordinator: Any) -> int:
        async with coordinator._lock:
            return len(self.policy._active(coordinator, "worker"))

    async def _fill(self, coordinator: Any, planner: str, snap: dict[str, Any]) -> None:
        free = self.workers - await self._busy(coordinator)
        ready = int((snap.get("counts") or {}).get("ready") or 0)
        while free > 0 and ready > 0:
            claimed = await post("pool/claim", {})
            task = claimed.get("task") if claimed.get("success") else None
            if not isinstance(task, dict):
                return
            if not await self._spawn(planner, task, str(claimed.get("brief") or "")):
                return
            free -= 1
            ready -= 1
            self._idle_told = False

    async def _spawn(self, planner: str, task: dict[str, Any], brief: str) -> bool:
        ctx = self.root_ctx or {}
        spawner = ctx.get("spawn_child_agent")
        task_id = str(task.get("id") or "")
        if not callable(spawner) or not task_id:
            return False
        title = " ".join(str(task.get("title") or "Task").split())[:48]
        name = title if not title.startswith(("Planner", "Verifier")) else f"Task {title}"
        turns = int(task.get("turn_budget") or self.turns)
        parent_ctx = dict(ctx)
        parent_ctx.update(agent_id=planner, parent_id=ctx.get("agent_id"))
        token = POOL_TASK.set(task_id)
        try:
            result = await spawner(
                parent_ctx=parent_ctx,
                name=name,
                task=brief or str(task.get("objective") or title),
                skills=[str(s) for s in task.get("skills") or []][:5],
                parent_history=[],
                pool_task={"id": task_id, "turns": turns, "minutes": self.minutes},
            )
        except Exception as exc:
            logger.exception("Striker pool: could not spawn a Striker for %s", task_id)
            result = {"success": False, "error": str(exc)}
        finally:
            POOL_TASK.reset(token)
        agent_id = result.get("agent_id") if isinstance(result, dict) else None
        if not result.get("success") or not isinstance(agent_id, str):
            await post(
                f"pool/{task_id}/release",
                {"reason": f"spawn failed: {str(result.get('error') or '')[:300]}"},
            )
            return False
        self.strikers[agent_id] = Striker(
            task_id=task_id, agent_id=agent_id, title=title, turn_cap=turns
        )
        await post("pool/heartbeat", {"items": [{"task_id": task_id, "agent_id": agent_id}]})
        logger.info("Striker pool: %s started %s (%s)", agent_id, task_id, title)
        return True

    async def _adopt(self, coordinator: Any) -> None:
        """After a resume: keep Strikers that came back, requeue tasks that did not."""
        snap = await get("pool")
        if snap.get("success") is False:
            return
        self._adopted = True
        async with coordinator._lock:
            statuses = dict(coordinator.statuses)
        for row in snap.get("tasks") or []:
            if row.get("status") != "in_progress":
                continue
            agent_id = str(row.get("agent_id") or "")
            if agent_id and statuses.get(agent_id) not in (None, *_TERMINAL):
                self.strikers[agent_id] = Striker(
                    task_id=str(row["id"]),
                    agent_id=agent_id,
                    title=str(row.get("title") or ""),
                    turn_cap=int(row.get("turn_budget") or self.turns),
                    turns=int(row.get("turns_used") or 0),
                )
            else:
                await post(f"pool/{row['id']}/release", {"reason": "the engine restarted"})

    async def _reconcile(self, coordinator: Any) -> None:
        """Strikers that ended without a Relay get one (or their task is requeued)."""
        async with coordinator._lock:
            statuses = {aid: coordinator.statuses.get(aid) for aid in self.strikers}
            errors = {aid: str(coordinator.errors.get(aid) or "") for aid in self.strikers}
        for agent_id, status in statuses.items():
            striker = self.strikers[agent_id]
            if status not in _TERMINAL:
                continue
            self.strikers.pop(agent_id, None)
            if striker.relayed:
                continue
            striker.relayed = True
            if striker.loop_reason:
                await self._relay(
                    striker,
                    status="blocked",
                    summary=f"Stopped by the loop guard: {striker.loop_reason}",
                    blocker=f"loop: {striker.loop_reason}",
                    loop=True,
                )
            elif striker.stopping:
                await self._relay(
                    striker,
                    status="partial",
                    summary=f"Stopped by Senko ({striker.stopping}) before its Relay.",
                )
            elif status in ("failed", "crashed"):
                error = errors.get(agent_id, "")
                await post(
                    f"pool/{striker.task_id}/release",
                    {
                        "reason": f"the Striker {status}: {error[:300]}",
                        "provider_error": bool(_PROVIDER_ERROR.search(error)),
                    },
                )
                self._notes.append(f"{striker.title}: Striker {status}, task requeued")
                self._schedule_digest()
            else:
                await self._relay(
                    striker, status="partial", summary="The Striker ended without agent_finish."
                )

    async def _relay(
        self,
        striker: Striker,
        *,
        status: str,
        summary: str,
        tried: list[str] | None = None,
        next_steps: list[str] | None = None,
        blocker: str = "",
        source: str = "auto",
        loop: bool = False,
    ) -> None:
        payload = {
            "status": status,
            "summary": summary[:4000],
            "tried": tried or [],
            "next_steps": next_steps or [],
            "blocker": blocker[:1000],
            "source": source,
            "turns": striker.turns,
            "loop": loop,
            "agent_id": striker.agent_id,
        }
        await post(f"pool/{striker.task_id}/relay", payload)
        self._relays.append(f"{striker.title} ({status})")
        self._schedule_digest()

    async def _enforce_time(self, coordinator: Any) -> None:
        now = time.monotonic()
        for striker in list(self.strikers.values()):
            elapsed = now - striker.started
            if not striker.wrapped and elapsed >= WRAP_AT * self.seconds:
                striker.wrapped = True
                minutes = f"{int(elapsed // 60)} of {self.minutes} minutes"
                await coordinator.steer(
                    striker.agent_id, WRAP_NOTE.format(used=minutes, cap="time cap")
                )
            if not striker.stopping and elapsed >= self.seconds + GRACE_S:
                await self._stop(coordinator, striker, "time cap reached")

    async def _stop(self, coordinator: Any, striker: Striker, why: str) -> None:
        striker.stopping = why
        await coordinator.request_stop(striker.agent_id)
        logger.info("Striker pool: stopping %s (%s)", striker.agent_id, why)

    async def _heartbeat(self, coordinator: Any) -> None:
        if not self.strikers:
            return
        items = [
            {"task_id": s.task_id, "agent_id": s.agent_id, "turns": s.turns}
            for s in self.strikers.values()
        ]
        answer = await post("pool/heartbeat", {"items": items})
        stop = set(answer.get("stop") or [])
        for striker in list(self.strikers.values()):
            if striker.task_id in stop and not striker.stopping:
                await self._stop(coordinator, striker, "task cancelled")

    # -- digest for Cortex --------------------------------------------------------------

    def _note_counts(self, snap: dict[str, Any]) -> None:
        counts = {k: int(v or 0) for k, v in (snap.get("counts") or {}).items()}
        if counts != self._counts:
            self._counts = counts
            self._changed = True
        state = get_global_report_state()
        if state is None:
            return
        with contextlib.suppress(Exception):
            filed = len(state.get_existing_vulnerabilities() or [])
            if self._findings_seen >= 0 and filed > self._findings_seen:
                self._notes.append(f"{filed - self._findings_seen} new finding(s) filed")
                self._schedule_digest()
            self._findings_seen = filed

    def _schedule_digest(self) -> None:
        self._changed = True
        if self._digest_at is None:
            self._digest_at = time.monotonic() + DIGEST_DEBOUNCE_S

    async def _maybe_digest(
        self, coordinator: Any, planner: str | None, snap: dict[str, Any]
    ) -> None:
        if planner is None:
            return
        now = time.monotonic()
        counts = self._counts
        running = len(self.strikers)
        idle = (
            not counts.get("ready")
            and not counts.get("pending")
            and running == 0
            and not self._idle_told
            and bool(snap.get("tasks"))
        )
        if idle:
            self._idle_told = True
            self._notes.append("the queue is empty and no Striker is running")
            self._schedule_digest()
        due = self._digest_at is not None and now >= self._digest_at
        if not due and self._changed and now - self._last_digest >= DIGEST_HEARTBEAT_S:
            due = True  # quiet heartbeat: only when something changed
        if not due:
            return
        lines = ["[Grid digest]"]
        if self._relays:
            lines.append("Relays: " + "; ".join(self._relays[-12:]))
        lines += [f"- {n}" for n in self._notes[-8:]]
        slots = f"{running}/{self.workers} Strikers running"
        queue = ", ".join(f"{k} {v}" for k, v in sorted(counts.items()) if v) or "empty"
        lines.append(f"Queue: {queue}. {slots}.")
        if snap.get("hypotheses_open"):
            lines.append(
                f"Open hypotheses: {snap['hypotheses_open']}; close the ones a Relay settled "
                "(close_hypothesis)."
            )
        if idle or (not counts.get("ready") and running < self.workers):
            lines.append(
                "Slots are free and nothing is ready: queue follow-up tasks with "
                "queue_tasks, or report to Main with agent_finish if the work is done."
            )
        else:
            lines.append("Read the Relays (list_queue), queue follow-ups if needed, then wait.")
        await coordinator.send(
            planner,
            {"from": "senko-grid", "type": "pool_digest", "content": "\n".join(lines)},
            interrupt=False,
        )
        self._relays.clear()
        self._notes.clear()
        self._digest_at = None
        self._changed = False
        self._last_digest = now

    # -- hooks from the agents' own loops -----------------------------------------------

    def on_llm_turn(self, ctx: dict[str, Any], turns: int, input_items: list[Any]) -> None:
        striker = self.strikers.get(str(ctx.get("agent_id") or ""))
        if striker is None:
            return
        striker.turns = turns
        cap = striker.turn_cap
        if not striker.wrapped and turns >= WRAP_AT * cap:
            striker.wrapped = True
            used = f"turn {turns} of {cap}"
            input_items.append(
                {"role": "user", "content": WRAP_NOTE.format(used=used, cap="turn cap")}
            )
        elif turns >= cap and not striker.stopping:
            input_items.append(
                {
                    "role": "user",
                    "content": f"[Striker pool] Turn cap {cap} reached. Call agent_finish "
                    "now with your Relay.",
                }
            )
        if turns >= cap + GRACE_TURNS and not striker.stopping:
            coordinator = (self.root_ctx or {}).get("coordinator")
            if coordinator is not None:
                self._spawn_side(self._stop(coordinator, striker, "turn cap reached"))

    def on_tool_result(self, ctx: dict[str, Any], tool: str, arguments: str, result: str) -> None:
        striker = self.strikers.get(str(ctx.get("agent_id") or ""))
        if striker is None:
            return
        if tool == "agent_finish":
            self._finished(striker, arguments, result)
            return
        failed = bool(_FAILED.search(result[:2000]))
        striker.calls.append((tool, _digest(arguments), failed, _digest(result)))
        del striker.calls[: -max(LOOP_WINDOW, LOOP_SAME_ANSWER)]
        why = self._loop_reason(striker.calls)
        if not why:
            return
        striker.calls.clear()
        coordinator = (self.root_ctx or {}).get("coordinator")
        if coordinator is None:
            return
        if not striker.loop_warned:
            striker.loop_warned = True
            self._spawn_side(coordinator.steer(striker.agent_id, LOOP_WARN.format(why=why)))
            return
        striker.loop_reason = why
        self._notes.append(f"{striker.title}: stopped by the loop guard ({why})")
        self._spawn_side(self._stop(coordinator, striker, f"loop: {why}"))

    @staticmethod
    def _loop_reason(calls: list[tuple[str, str, bool, str]]) -> str:
        last = calls[-LOOP_FAILS:]
        if len(last) == LOOP_FAILS and all(c[2] for c in last) and len({c[:2] for c in last}) == 1:
            return f"{last[0][0]} failed {LOOP_FAILS} times with the same input"
        window = calls[-LOOP_WINDOW:]
        if window:
            top = max({c[:2] for c in window}, key=lambda k: sum(1 for c in window if c[:2] == k))
            if sum(1 for c in window if c[:2] == top) >= LOOP_REPEATS:
                return f"the same {top[0]} call {LOOP_REPEATS}+ times in a row of {len(window)}"
        same = calls[-LOOP_SAME_ANSWER:]
        if (
            len(same) == LOOP_SAME_ANSWER
            and len({c[0] for c in same}) == 1
            and len({c[3] for c in same}) == 1
            and len({c[1] for c in same}) > 1
        ):
            return f"{same[0][0]} gave the same answer to {LOOP_SAME_ANSWER} different inputs"
        return ""

    def _finished(self, striker: Striker, arguments: str, result: str) -> None:
        if striker.relayed or '"agent_completed": true' not in result:
            return
        try:
            args = json.loads(arguments or "{}")
        except ValueError:
            args = {}
        if not isinstance(args, dict):
            args = {}
        striker.relayed = True
        findings = [str(f) for f in args.get("findings") or []]
        summary = str(args.get("result_summary") or "")
        if findings:
            summary += "\nFindings:\n" + "\n".join(f"- {f}" for f in findings[:15])
        open_items = [str(o) for o in args.get("open_items") or []]
        recs = [str(r) for r in args.get("final_recommendations") or []]
        success = args.get("success", True) is not False
        status = "done" if success and not open_items else "partial" if success else "blocked"
        self._spawn_side(
            self._relay(
                striker,
                status=status,
                summary=summary or "(no summary)",
                tried=[],
                next_steps=(open_items + recs)[:20],
                blocker="" if success else (open_items[0] if open_items else summary[:300]),
                source="worker",
            )
        )


_DISPATCHER: Dispatcher | None = None


def make_dispatcher(policy: Any, workers: int) -> Dispatcher | None:
    global _DISPATCHER  # noqa: PLW0603  # one pool per engine process
    if not pool_enabled():
        return None
    _DISPATCHER = Dispatcher(
        policy, workers=workers, turns=striker_turns(), minutes=striker_minutes()
    )
    return _DISPATCHER


# -- Cortex's tools -----------------------------------------------------------------------


TaskRole = Literal["recon", "mapping", "vuln", "exploit", "general"]


class QueuedTask(BaseModel):
    title: str = Field(description="Short, unique title, e.g. 'IDOR on /api/orders/{id}'.")
    objective: str = Field(
        description="What to test and where, what success looks like, what is already known."
    )
    role: TaskRole = Field(default="general", description="The kind of work.")
    priority: int = Field(default=50, description="0-100; higher starts first.")
    prerequisites: list[str] = Field(
        default_factory=list,
        description="Ids (tsk_...) or titles of tasks that must end first, also earlier "
        "tasks of this call.",
    )
    mutating: bool = Field(
        default=False, description="True when the task changes data on the target."
    )
    host: str = Field(default="", description="The host it works on (optional).")
    turns: int = Field(
        default=0, description="Only if it needs more than the default turns (at most double)."
    )
    skills: list[str] = Field(default_factory=list, description="1-3 skill names (optional).")
    hypothesis: str = Field(
        default="", description="The hypothesis id (hyp_...) this task tests (optional)."
    )
    new_evidence: str = Field(
        default="",
        description="Only to re-test a refuted or abandoned hypothesis: what is new since.",
    )


def _clean_items(tasks: list[QueuedTask]) -> list[dict[str, Any]]:
    return [t.model_dump() if isinstance(t, QueuedTask) else dict(t) for t in tasks]


@function_tool(timeout=60)
async def queue_tasks(ctx: RunContextWrapper, tasks: list[QueuedTask]) -> str:
    """Cortex only (Striker pool): put up to 4 tasks on the Grid's queue.

    Senko starts a Striker for each task as soon as a worker slot is free, best
    priority first, after its prerequisites ended. Duplicates of open or finished
    tasks are refused; queue a follow-up with a title that says what is new.

    Args:
        tasks: 1 to 4 tasks, each one focused objective for one worker.
    """
    del ctx
    if not isinstance(tasks, list) or not tasks:
        return json.dumps({"success": False, "error": "give 1 to 4 tasks"})
    if len(tasks) > MAX_QUEUE:
        return json.dumps(
            {"success": False, "error": f"at most {MAX_QUEUE} tasks per call; queue the rest next"}
        )
    items = _clean_items(tasks)
    for item in items:
        skills = [str(s) for s in item.get("skills") or []]
        error = validate_requested_skills(skills) if skills else None
        if error:
            return json.dumps({"success": False, "error": f"{item.get('title')}: {error}"})
    return json.dumps(await post("pool/queue", {"tasks": items}), ensure_ascii=False)


@function_tool(timeout=30)
async def list_queue(ctx: RunContextWrapper) -> str:
    """Cortex only (Striker pool): the Grid's task queue and each task's Relay."""
    del ctx
    snap = await get("pool")
    if snap.get("success") is False:
        return json.dumps(snap)
    rows = []
    for row in snap.get("tasks") or []:
        line = {
            "id": row.get("id"),
            "title": row.get("title"),
            "status": "ready" if row.get("ready") else row.get("status"),
            "priority": row.get("priority"),
        }
        if row.get("prerequisites"):
            line["after"] = row["prerequisites"]
        if row.get("relay"):
            line["relay"] = row["relay"]
        if row.get("note"):
            line["note"] = row["note"]
        rows.append(line)
    return json.dumps({"success": True, "counts": snap.get("counts"), "tasks": rows[-60:]})


@function_tool(timeout=30)
async def cancel_tasks(ctx: RunContextWrapper, task_ids: list[str], reason: str = "") -> str:
    """Cortex only (Striker pool): cancel queued tasks; a running task's Striker is stopped.

    Args:
        task_ids: Grid task ids (tsk_...).
        reason: Why, one line (shown on the Grid).
    """
    del ctx
    ids = [str(t) for t in task_ids or [] if str(t).startswith("tsk_")][:20]
    if not ids:
        return json.dumps({"success": False, "error": "give Grid task ids (tsk_...)"})
    return json.dumps(await post("pool/cancel", {"task_ids": ids, "reason": reason[:300]}))


POOL_TOOL_NAMES = frozenset({"queue_tasks", "list_queue", "cancel_tasks"})


def pool_tools() -> tuple[Tool, ...]:
    return (queue_tasks, list_queue, cancel_tasks)


__all__ = [
    "POOL_PLANNER_RULES",
    "POOL_TASK",
    "POOL_TOOL_NAMES",
    "POOL_WORKER_RULES",
    "Dispatcher",
    "make_dispatcher",
    "pool_enabled",
    "pool_tools",
]
