"""Agent-flow graph and live agent view for one run directory.

Turns what a scan writes to disk (``.state/agents.json``, the per-agent SDK
sessions in ``.state/agents.db``, ``vulnerabilities.json``, ``run.json`` and the
operator inbox) into a typed graph:

- ``start``  the run itself (targets, operator instruction)
- ``goal``   the root agent and what it was asked to achieve
- ``intent`` a sub-agent and the task it was handed
- ``fact``   what an agent reported back when it finished
- ``vuln``   a vulnerability an agent filed
- ``hint``   an operator instruction, or open items / next steps an agent left

Edges say how they connect: ``spawn`` (an agent started another), ``handoff``
(a finished agent's report came in before its parent started the next agent,
so that agent picked up the work), ``message`` (agent-to-agent message),
``output`` (an agent produced a fact or vuln, a fact left hints) and ``steer``
(an operator instruction went to an agent).
"""

from __future__ import annotations

import json
import threading
from typing import TYPE_CHECKING, Any

from strix.core.operator_inbox import CHAT_PREFIX, DONE_DIR_NAME, OPERATOR_PREFIX, inbox_dir
from strix.core.paths import runtime_state_dir
from strix.interface.viewer.transcript import (
    build_run_state,
    read_run_summary,
    read_vulnerabilities,
)


if TYPE_CHECKING:
    from pathlib import Path


LABEL_CHARS = 140
DETAIL_CHARS = 4000
EVENT_TEXT_CHARS = 6000
MAX_EVENTS_PER_AGENT = 400
MAX_LOG_EVENTS = 800
FINISH_TOOLS = {"agent_finish", "finish_scan"}


def _clip(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    text = text.strip()
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def _first_line(value: Any, limit: int = LABEL_CHARS) -> str:
    text = str(value or "").strip()
    for raw in text.splitlines():
        line = raw.strip(" #*-\t")
        if line:
            return _clip(line, limit)
    return ""


def _load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def read_steering(run_dir: Path) -> list[dict[str, Any]]:
    """Operator instructions for this run, queued and processed, oldest first."""
    folder = inbox_dir(run_dir)
    items: list[dict[str, Any]] = []
    for path in folder.glob("*.json"):
        item = _load_json(path, {})
        if isinstance(item, dict) and item.get("kind") != "answer":
            items.append({**item, "status": "queued", "error": None})
    for path in (folder / DONE_DIR_NAME).glob("*.json"):
        item = _load_json(path, {})
        # Answers to input requests are private to the waiting agent.
        if isinstance(item, dict) and item.get("kind") != "answer":
            items.append(item)
    items.sort(key=lambda i: str(i.get("created_at") or i.get("processed_at") or ""))
    return items


def _result_dict(event: dict[str, Any]) -> dict[str, Any]:
    result = event["data"].get("result")
    if isinstance(result, str):
        try:
            result = json.loads(result)
        except json.JSONDecodeError:
            return {}
    return result if isinstance(result, dict) else {}


def _strip_operator(text: str) -> str:
    for prefix in (OPERATOR_PREFIX, CHAT_PREFIX):
        if text.startswith(prefix):
            return text[len(prefix) :].strip()
    return text


def _agent_rows(
    run_dir: Path, state: dict[str, Any], vulns: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    raw = _load_json(runtime_state_dir(run_dir) / "agents.json", {})
    metadata = raw.get("metadata") if isinstance(raw, dict) else None
    metadata = metadata if isinstance(metadata, dict) else {}
    by_agent: dict[str, list[dict[str, Any]]] = {}
    for event in state["events"]:
        by_agent.setdefault(str(event.get("agent_id")), []).append(event)
    vuln_count: dict[str, int] = {}
    for vuln in vulns:
        aid = str(vuln.get("agent_id") or "")
        vuln_count[aid] = vuln_count.get(aid, 0) + 1

    rows = []
    for agent in state["agents"]:
        aid = agent["id"]
        events = by_agent.get(aid, [])
        found = metadata.get(aid)
        meta: dict[str, Any] = found if isinstance(found, dict) else {}
        tools = [e for e in events if e["type"] == "tool"]
        running = [e for e in tools if e["data"].get("status") == "running"]
        said = [
            e
            for e in events
            if e["type"] == "chat"
            and e["data"].get("role") == "assistant"
            and e["data"].get("content")
        ]
        stamps = [str(e.get("timestamp")) for e in events if e.get("timestamp")]
        rows.append(
            {
                "id": aid,
                "name": agent.get("name") or aid,
                "parent_id": agent.get("parent_id"),
                "status": agent.get("status"),
                "error": agent.get("error_message"),
                "task": _clip(meta.get("task") or "", DETAIL_CHARS),
                "skills": meta.get("skills") or [],
                "tool_calls": len(tools),
                "current_tool": running[-1]["data"].get("tool_name") if running else None,
                "last_message": _clip(said[-1]["data"]["content"], 600) if said else None,
                "finding_count": vuln_count.get(aid, 0),
                "first_at": min(stamps) if stamps else None,
                "last_at": max(stamps) if stamps else None,
            }
        )
    return rows, by_agent


def build_flow(run_dir: Path) -> dict[str, Any]:  # noqa: PLR0912, PLR0915
    state = build_run_state(run_dir)
    summary = read_run_summary(run_dir)
    vulns = [v for v in read_vulnerabilities(run_dir) if isinstance(v, dict)]
    steering = read_steering(run_dir)
    agents, by_agent = _agent_rows(run_dir, state, vulns)
    known = {a["id"] for a in agents}
    root = next((a for a in agents if not a["parent_id"]), None)

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    def node(node_id: str, kind: str, label: str, **extra: Any) -> None:
        nodes.append({"id": node_id, "type": kind, "label": label or kind, **extra})

    def edge(source: str, target: str, kind: str, label: str | None = None) -> None:
        edges.append(
            {"id": f"{kind}:{source}>{target}", "source": source, "target": target, "kind": kind}
            | ({"label": label} if label else {})
        )

    targets = [
        str(t.get("original"))
        for t in summary.get("targets_info") or []
        if isinstance(t, dict) and t.get("original")
    ]
    instruction = str(summary.get("user_instruction") or "")
    node(
        "start",
        "start",
        ", ".join(targets[:3]) + (f" +{len(targets) - 3}" if len(targets) > 3 else "")
        or "Run started",
        detail=_clip(instruction, DETAIL_CHARS),
        status=summary.get("status"),
        at=summary.get("start_time"),
    )

    # Agents: the root is the goal, every sub-agent an intent.
    spawn_at: dict[str, str] = {}
    for agent in agents:
        for event in by_agent.get(agent["id"], []):
            if event["type"] == "tool" and event["data"].get("tool_name") == "create_agent":
                child = _result_dict(event).get("agent_id")
                if isinstance(child, str):
                    spawn_at[child] = str(event.get("timestamp") or "")
    for agent in agents:
        aid = agent["id"]
        is_root = agent is root
        node(
            f"agent:{aid}",
            "goal" if is_root else "intent",
            agent["name"] if not is_root else (_first_line(agent["task"]) or agent["name"]),
            agent_id=aid,
            agent_name=agent["name"],
            status=agent["status"],
            detail=agent["task"],
            current_tool=agent["current_tool"],
            tool_calls=agent["tool_calls"],
            at=spawn_at.get(aid) or agent["first_at"],
        )
        parent = agent["parent_id"]
        if is_root:
            edge("start", f"agent:{aid}", "spawn")
        elif parent in known:
            edge(f"agent:{parent}", f"agent:{aid}", "spawn")
        else:
            edge("start", f"agent:{aid}", "spawn")

    # Facts and hints from finish reports; agent-to-agent messages.
    facts_by_parent: dict[str, list[tuple[str, str, str]]] = {}
    message_pairs: dict[tuple[str, str], int] = {}
    parent_of = {a["id"]: a["parent_id"] for a in agents}
    for agent in agents:
        aid = agent["id"]
        for event in by_agent.get(aid, []):
            if event["type"] != "tool":
                continue
            data = event["data"]
            tool = data.get("tool_name")
            args = data.get("args") if isinstance(data.get("args"), dict) else {}
            at = str(event.get("timestamp") or "")
            if tool in FINISH_TOOLS and data.get("status") != "failed":
                text = args.get("result_summary") or args.get("executive_summary") or ""
                fact_id = f"fact:{aid}:{event['id']}"
                findings = [str(f) for f in args.get("findings") or []]
                node(
                    fact_id,
                    "fact",
                    _first_line(text) or "Finished",
                    agent_id=aid,
                    agent_name=agent["name"],
                    detail=_clip(text, DETAIL_CHARS),
                    items=findings[:20],
                    success=args.get("success", True),
                    at=at,
                )
                edge(f"agent:{aid}", fact_id, "output")
                parent = parent_of.get(aid)
                if parent:
                    facts_by_parent.setdefault(parent, []).append((at, fact_id, aid))
                left = [str(i) for i in (args.get("open_items") or [])] + [
                    str(i) for i in (args.get("final_recommendations") or [])
                ]
                if tool == "finish_scan" and args.get("recommendations"):
                    left.append(str(args["recommendations"]))
                if left:
                    hint_id = f"hint:{aid}:{event['id']}"
                    node(
                        hint_id,
                        "hint",
                        _first_line(left[0]),
                        agent_id=aid,
                        agent_name=agent["name"],
                        detail=_clip("\n".join(f"- {i}" for i in left), DETAIL_CHARS),
                        items=left[:20],
                        source="agent",
                        at=at,
                    )
                    edge(fact_id, hint_id, "output")
            elif tool == "send_message_to_agent":
                target = args.get("target_agent_id")
                if isinstance(target, str) and target in known and target != aid:
                    key = (aid, target)
                    message_pairs[key] = message_pairs.get(key, 0) + 1
    for (src, dst), count in message_pairs.items():
        edge(f"agent:{src}", f"agent:{dst}", "message", f"{count} msg" if count > 1 else None)

    # Hand-off: the latest sibling report a parent had when it started an agent.
    for agent in agents:
        parent = agent["parent_id"]
        started = spawn_at.get(agent["id"]) or agent["first_at"]
        if not parent or not started:
            continue
        earlier = [
            f for f in facts_by_parent.get(parent, []) if f[0] < started and f[2] != agent["id"]
        ]
        if earlier:
            edge(max(earlier)[1], f"agent:{agent['id']}", "handoff")

    # Vulnerabilities, hung off the agent that filed them.
    for vuln in vulns:
        vid = str(vuln.get("id") or len(nodes))
        aid = str(vuln.get("agent_id") or "")
        source = f"agent:{aid}" if aid in known else (f"agent:{root['id']}" if root else "start")
        node(
            f"vuln:{vid}",
            "vuln",
            _clip(vuln.get("title") or "Vulnerability", LABEL_CHARS),
            finding_id=vid,
            agent_id=aid or None,
            agent_name=vuln.get("agent_name"),
            severity=str(vuln.get("severity") or "info").lower(),
            cvss=vuln.get("cvss"),
            endpoint=vuln.get("endpoint") or vuln.get("target"),
            at=vuln.get("timestamp"),
        )
        edge(source, f"vuln:{vid}", "output")

    # Operator instructions.
    for item in steering:
        sid = str(item.get("id") or "")
        aid = str(item.get("agent_id") or (root["id"] if root else ""))
        hint_id = f"steer:{sid}"
        node(
            hint_id,
            "hint",
            _first_line(item.get("message")),
            detail=_clip(item.get("message") or "", DETAIL_CHARS),
            agent_id=aid or None,
            source="operator",
            status=item.get("status"),
            error=item.get("error"),
            at=item.get("created_at"),
        )
        edge(hint_id, f"agent:{aid}" if aid in known else "start", "steer")

    counts: dict[str, int] = {}
    for n in nodes:
        counts[n["type"]] = counts.get(n["type"], 0) + 1
    return {
        "ready": True,
        "run": {
            "status": summary.get("status"),
            "finished": summary.get("finished", False),
            "start_time": summary.get("start_time"),
            "end_time": summary.get("end_time"),
        },
        "agents": agents,
        "nodes": nodes,
        "edges": edges,
        "counts": counts,
        "steering": steering,
    }


def _event_rows(state: dict[str, Any], agent_id: str | None, after: int) -> list[dict[str, Any]]:
    names = {a["id"]: a.get("name") or a["id"] for a in state["agents"]}
    out = []
    for event in state["events"]:
        aid = event.get("agent_id")
        if agent_id is not None and aid != agent_id:
            continue
        data = event["data"]
        seq = int(str(event["id"]).rsplit("_", 1)[-1] or 0)
        if seq <= after:
            continue
        row: dict[str, Any] = {"seq": seq, "at": event.get("timestamp")}
        if agent_id is None:
            row["agent_id"] = aid
            row["agent_name"] = names.get(aid, aid)
        if event["type"] == "chat":
            content = str(data.get("content") or "")
            role = data.get("role")
            operator = role == "user" and content.startswith((OPERATOR_PREFIX, CHAT_PREFIX))
            row["kind"] = "operator" if operator or role == "user" else str(role)
            row["text"] = _clip(_strip_operator(content), EVENT_TEXT_CHARS)
        elif event["type"] == "tool":
            row["kind"] = "tool"
            row["tool"] = data.get("tool_name")
            row["status"] = data.get("status")
            row["args"] = _clip(data.get("args") or {}, EVENT_TEXT_CHARS)
            row["result"] = (
                _clip(data.get("result"), EVENT_TEXT_CHARS)
                if data.get("result") is not None
                else None
            )
        else:
            continue
        out.append(row)
    return out


def agent_events(run_dir: Path, agent_id: str, *, after: int = 0) -> dict[str, Any]:
    """One agent's transcript: chat and tool events, newest last, bounded."""
    state = build_run_state(run_dir)
    out = _event_rows(state, agent_id, after)
    agent = next((a for a in state["agents"] if a["id"] == agent_id), None)
    return {
        "agent": agent,
        "events": out[-MAX_EVENTS_PER_AGENT:],
        "truncated": len(out) > MAX_EVENTS_PER_AGENT,
    }


def run_log(run_dir: Path, *, after: int = 0) -> dict[str, Any]:
    """The whole run as one timeline: what every agent said and did, in order."""
    state = build_run_state(run_dir)
    out = _event_rows(state, None, after)
    out.sort(key=lambda e: e["seq"])
    return {
        "agents": [
            {"id": a["id"], "name": a.get("name") or a["id"], "status": a.get("status")}
            for a in state["agents"]
        ],
        "events": out[-MAX_LOG_EVENTS:],
        "truncated": len(out) > MAX_LOG_EVENTS,
    }


class FlowCache:
    """Rebuild a run's flow only when one of its source files changed."""

    def __init__(self, max_entries: int = 32) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = {}
        self._max = max_entries

    @staticmethod
    def _stamp(run_dir: Path) -> tuple[Any, ...]:
        state = runtime_state_dir(run_dir)
        paths = [
            run_dir / "run.json",
            run_dir / "vulnerabilities.json",
            state / "agents.json",
            state / "agents.db",
            state / "agents.db-wal",
            inbox_dir(run_dir),
            inbox_dir(run_dir) / DONE_DIR_NAME,
        ]
        stamp: list[Any] = []
        for path in paths:
            try:
                st = path.stat()
                stamp.append((st.st_mtime_ns, st.st_size))
            except OSError:
                stamp.append(None)
        return tuple(stamp)

    def get(self, run_dir: Path) -> dict[str, Any]:
        key = str(run_dir)
        stamp = self._stamp(run_dir)
        with self._lock:
            hit = self._entries.get(key)
            if hit and hit[0] == stamp:
                return hit[1]
        flow = build_flow(run_dir)
        with self._lock:
            if len(self._entries) >= self._max:
                self._entries.pop(next(iter(self._entries)))
            self._entries[key] = (stamp, flow)
        return flow


__all__ = ["FlowCache", "agent_events", "build_flow", "read_steering"]
