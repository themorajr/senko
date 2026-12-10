"""Agent flow and live agents for a blackboard-mode run (STEP 7B-hf1).

A blackboard run has no single engine run: every task is its own worker. The
flow is drawn from the board instead of one run dir:

    start (target) -> Main -> Planner -> tasks (intent) -> handoff (fact) / findings (vuln)

with ``handoff`` edges from a prerequisite's handoff to the task that waited on it.
Live agents lists every worker that started, named after its task. Worker agent ids
are ``<task id>.<engine agent id>`` so the agent routes can find the right worker.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from pathlib import Path

    from senko.api.board import Board
    from senko.api.flow import FlowCache
    from senko.api.mission import Missions


SEP = "."
TASK_STATUS = {  # board task status -> the engine-style status the UI colours
    "pending": "waiting",
    "in_progress": "running",
    "done": "completed",
    "partial": "stopped",
    "blocked": "failed",
    "cancelled": "stopped",
}


def split_agent_id(agent_id: str) -> tuple[str, str] | None:
    """``tsk_x.abcd`` -> (``tsk_x``, ``abcd``); None for a plain engine agent id."""
    task_id, sep, inner = agent_id.partition(SEP)
    if not sep or not task_id.startswith("tsk_") or not inner:
        return None
    return task_id, inner


def _clip(text: Any, limit: int) -> str:
    value = str(text or "").strip()
    return value if len(value) <= limit else value[: limit - 1] + "…"


def build_board_flow(  # noqa: PLR0912, PLR0915
    run: dict[str, Any], board: Board, missions: Missions, flows: FlowCache
) -> dict[str, Any]:
    run_id = run["id"]
    tasks = board.tasks(run_id)
    handoffs = {h["task_id"]: h for h in board.handoffs(run_id)}
    events = board.events(run_id)
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    agents: list[dict[str, Any]] = []
    steering: list[dict[str, Any]] = []

    def node(node_id: str, kind: str, label: str, **extra: Any) -> None:
        nodes.append({"id": node_id, "type": kind, "label": label or kind, **extra})

    def edge(source: str, target: str, kind: str) -> None:
        edges.append(
            {"id": f"{kind}:{source}>{target}", "source": source, "target": target, "kind": kind}
        )

    charter = next((e for e in events if e["actor"] == "main" and e["kind"] == "charter"), None)
    main_events = [e for e in events if e["actor"] in ("main", "operator")]
    plans = [e for e in events if e["actor"] == "planner"]
    live = run["status"] in ("running", "queued", "stopping")
    node(
        "start",
        "start",
        "Mission",
        detail=_clip((charter or {}).get("detail", {}).get("charter"), 4000),
        status=run["status"],
        at=run.get("started_at"),
    )
    node(
        "main",
        "goal",
        _clip(main_events[-1]["summary"], 140) if main_events else "Main",
        agent_name="Main",
        status="running" if live else "completed",
        detail="\n\n".join(f"[{e['created_at'][11:19]}] {e['summary']}" for e in main_events[-12:]),
        at=charter["created_at"] if charter else None,
    )
    edge("start", "main", "spawn")
    node(
        "planner",
        "goal",
        _clip(plans[-1]["summary"], 140) if plans else "Planner",
        agent_name="Planner",
        status="running" if live else "completed",
        detail="\n\n".join(f"[{e['created_at'][11:19]}] {e['summary']}" for e in plans[-8:]),
        at=plans[0]["created_at"] if plans else None,
    )
    edge("main", "planner", "spawn")

    for task in tasks:
        tid = task["id"]
        worker_agent: str | None = None
        tool_calls = 0
        current_tool = None
        run_dir: Path | None = (
            missions.worker_run_dir(run_id, tid) if task.get("started_at") else None
        )
        if run_dir is not None:
            try:
                flow = flows.get(run_dir)
            except Exception:  # noqa: BLE001  # a half-written worker dir must not break the view
                flow = {}
            for agent in flow.get("agents", []):
                aid = f"{tid}{SEP}{agent['id']}"
                is_root = not agent.get("parent_id")
                if is_root:
                    worker_agent = aid
                    tool_calls = int(agent.get("tool_calls") or 0)
                    current_tool = agent.get("current_tool")
                agents.append(
                    {
                        **agent,
                        "id": aid,
                        "name": f"Worker · {task['title']}" if is_root else agent["name"],
                        "parent_id": f"{tid}{SEP}{agent['parent_id']}"
                        if agent.get("parent_id")
                        else None,
                        "task_id": tid,
                    }
                )
            steering += [
                {**s, "agent_id": f"{tid}{SEP}{s['agent_id']}" if s.get("agent_id") else None}
                for s in flow.get("steering", [])
            ]
        node(
            f"task:{tid}",
            "intent",
            task["title"],
            agent_id=worker_agent,
            agent_name=f"{task['role']} worker",
            status=TASK_STATUS.get(task["status"], task["status"]),
            detail=str(task["objective"]),
            current_tool=current_tool,
            tool_calls=tool_calls,
            at=task.get("started_at") or task.get("created_at"),
        )
        prereqs = [p for p in task.get("prerequisites") or [] if p in {t["id"] for t in tasks}]
        if prereqs:
            for pre in prereqs:
                source = f"handoff:{pre}" if pre in handoffs else f"task:{pre}"
                edge(source, f"task:{tid}", "handoff")
        elif task.get("parent_id") and task["parent_id"] in handoffs:
            edge(f"handoff:{task['parent_id']}", f"task:{tid}", "handoff")
        else:
            edge("planner", f"task:{tid}", "spawn")
        handoff = handoffs.get(tid)
        if handoff is not None:
            detail = handoff["summary"]
            if handoff.get("blocker"):
                detail += f"\n\nBlocker: {handoff['blocker']}"
            node(
                f"handoff:{tid}",
                "fact",
                _clip(handoff["summary"], 140),
                agent_id=worker_agent,
                detail=_clip(detail, 4000),
                items=list(handoff.get("next_steps") or [])[:20],
                success=handoff["status"] != "blocked",
                status=handoff["status"],
                at=handoff["created_at"],
            )
            edge(f"task:{tid}", f"handoff:{tid}", "output")

    for finding in board.findings(run_id):
        if finding["status"] == "false_positive":
            continue
        refs = str(finding.get("report_ref") or "").split()
        source = f"task:{finding['task_id']}" if finding.get("task_id") else "planner"
        node(
            f"finding:{finding['id']}",
            "vuln",
            _clip(finding["title"], 140),
            finding_id=refs[0] if refs else None,
            severity=finding["severity"],
            endpoint=finding.get("endpoint"),
            status=finding["status"],
            detail=_clip(finding.get("summary"), 4000),
            at=finding.get("created_at"),
        )
        edge(source, f"finding:{finding['id']}", "output")

    counts: dict[str, int] = {}
    for n in nodes:
        counts[n["type"]] = counts.get(n["type"], 0) + 1
    return {
        "ready": True,
        "run": {
            "status": run["status"],
            "finished": run["status"] not in ("running", "queued", "stopping"),
            "start_time": run.get("started_at"),
            "end_time": run.get("ended_at"),
        },
        "agents": agents,
        "nodes": nodes,
        "edges": edges,
        "counts": counts,
        "steering": steering,
        "mode": "blackboard",
    }


__all__ = ["build_board_flow", "split_agent_id"]
