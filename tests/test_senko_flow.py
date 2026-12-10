"""STEP 5: agent-flow graph, live agent events and headless steering."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from agents.memory import SQLiteSession
from fastapi.testclient import TestClient

from senko.api.app import create_app
from senko.api.flow import FlowCache, agent_events, build_flow
from strix.core import execution
from strix.core.agents import AgentCoordinator
from strix.core.operator_inbox import OPERATOR_PREFIX, process_inbox_once
from tests.senko_flow_fixture import AUTH, IDOR, RECON, ROOT, SQLI, seed_run_dir
from tests.test_senko_api import FakeLauncher, _configure_llm, _target, _tenant


if TYPE_CHECKING:
    from pathlib import Path


def _edges(flow: dict[str, Any], kind: str) -> set[tuple[str, str]]:
    return {(e["source"], e["target"]) for e in flow["edges"] if e["kind"] == kind}


def test_build_flow_types_and_edges(tmp_path: Path) -> None:
    flow = build_flow(seed_run_dir(tmp_path / "run"))
    by_id = {n["id"]: n for n in flow["nodes"]}

    assert by_id[f"agent:{ROOT}"]["type"] == "goal"
    assert by_id[f"agent:{AUTH}"]["type"] == "intent"
    assert by_id[f"agent:{AUTH}"]["detail"].startswith("Test the admin login")
    assert by_id["start"]["label"] == "https://shop.example.com"
    assert flow["counts"] == {"start": 1, "goal": 1, "intent": 4, "fact": 2, "hint": 2, "vuln": 2}

    assert _edges(flow, "spawn") == {
        ("start", f"agent:{ROOT}"),
        (f"agent:{ROOT}", f"agent:{RECON}"),
        (f"agent:{ROOT}", f"agent:{SQLI}"),
        (f"agent:{ROOT}", f"agent:{AUTH}"),
        (f"agent:{AUTH}", f"agent:{IDOR}"),
    }
    recon_fact = next(
        n["id"] for n in flow["nodes"] if n["type"] == "fact" and n["agent_id"] == RECON
    )
    # Recon reported before the root started the SQLi and Auth agents: they picked it up.
    assert _edges(flow, "handoff") == {
        (recon_fact, f"agent:{SQLI}"),
        (recon_fact, f"agent:{AUTH}"),
    }
    assert _edges(flow, "message") == {(f"agent:{ROOT}", f"agent:{AUTH}")}
    assert (f"agent:{SQLI}", "vuln:vuln-0001") in _edges(flow, "output")
    assert ("steer:st_seed01", f"agent:{AUTH}") in _edges(flow, "steer")
    hint = next(n for n in flow["nodes"] if n["type"] == "hint" and n.get("source") == "agent")
    assert hint["label"] == "Password reset flow not tested"

    agents = {a["id"]: a for a in flow["agents"]}
    assert agents[AUTH]["current_tool"] == "browser_action"
    assert agents[SQLI]["finding_count"] == 1
    assert agents[IDOR]["parent_id"] == AUTH


def test_flow_on_empty_run_dir(tmp_path: Path) -> None:
    flow = build_flow(tmp_path)
    assert [n["type"] for n in flow["nodes"]] == ["start"]
    assert flow["edges"] == []


def test_flow_cache_rebuilds_on_change(tmp_path: Path) -> None:
    run_dir = seed_run_dir(tmp_path / "run")
    cache = FlowCache()
    first = cache.get(run_dir)
    assert cache.get(run_dir) is first
    vulns = json.loads((run_dir / "vulnerabilities.json").read_text())
    vulns.append({"id": "v3", "title": "XSS", "severity": "low", "agent_id": AUTH})
    (run_dir / "vulnerabilities.json").write_text(json.dumps(vulns) + " ", encoding="utf-8")
    assert cache.get(run_dir)["counts"]["vuln"] == 3


def test_agent_events_marks_operator_messages(tmp_path: Path) -> None:
    run_dir = seed_run_dir(tmp_path / "run")
    out = agent_events(run_dir, AUTH)
    kinds = [e["kind"] for e in out["events"]]
    assert "operator" in kinds
    operator = next(e for e in out["events"] if e["kind"] == "operator")
    assert operator["text"] == "Skip brute force."
    last = out["events"][-1]
    assert last["kind"] == "tool"
    assert last["tool"] == "browser_action"
    assert last["status"] == "running"
    later = agent_events(run_dir, AUTH, after=operator["seq"])
    assert all(e["seq"] > operator["seq"] for e in later["events"])


class _Stream:
    def __init__(self) -> None:
        self.cancelled: list[str] = []

    def cancel(self, mode: str = "immediate") -> None:
        self.cancelled.append(mode)


@pytest.mark.asyncio
async def test_steer_keeps_status_and_cuts_the_turn() -> None:
    coordinator = AgentCoordinator()
    await coordinator.register("root", "Senko", parent_id=None)
    await coordinator.register("kid", "Kid", parent_id="root")
    stream = _Stream()
    await coordinator.attach_runtime("kid", interrupt_on_message=False, resumable=False)
    await coordinator.attach_stream("kid", stream)

    assert await coordinator.steer("kid", "look at /admin")
    assert coordinator.statuses["kid"] == "running"
    assert stream.cancelled == ["after_turn"]
    assert coordinator.pending_counts["kid"] == 1
    assert await coordinator.take_steer("kid")
    assert not await coordinator.take_steer("kid")

    await coordinator.set_status("kid", "completed")
    assert not await coordinator.steer("kid", "too late")
    assert await coordinator.root_agent_id() == "root"


@pytest.mark.asyncio
async def test_inbox_delivers_and_records_outcomes(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    inbox = run_dir / ".state" / "inbox"
    inbox.mkdir(parents=True)
    coordinator = AgentCoordinator()
    await coordinator.register("root", "Senko", parent_id=None)
    await coordinator.register("done1", "Old", parent_id="root")
    await coordinator.set_status("done1", "completed")

    (inbox / "st_a.json").write_text(json.dumps({"id": "st_a", "message": "go deeper"}))
    (inbox / "st_b.json").write_text(
        json.dumps({"id": "st_b", "agent_id": "done1", "message": "x"})
    )
    (inbox / "st_c.json").write_text(json.dumps({"id": "st_c", "message": "  "}))
    assert await process_inbox_once(coordinator, run_dir) == 3

    done = {p.stem: json.loads(p.read_text()) for p in (inbox / "done").glob("*.json")}
    assert done["st_a"]["status"] == "delivered"
    assert done["st_a"]["agent_id"] == "root"
    assert done["st_b"]["status"] == "rejected"
    assert done["st_c"]["error"] == "empty message"
    assert not list(inbox.glob("*.json"))
    mailbox = coordinator.runtimes["root"].mailbox
    assert mailbox[0]["content"] == f"{OPERATOR_PREFIX}\ngo deeper"


@pytest.mark.asyncio
async def test_headless_loop_hands_over_steering_without_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    coordinator = AgentCoordinator()
    await coordinator.register("root", "Senko", parent_id=None)
    session = SQLiteSession("root", str(tmp_path / "s.db"))
    await coordinator.attach_runtime(
        "root", session=session, interrupt_on_message=False, resumable=False
    )
    inputs: list[Any] = []

    async def fake_cycle(*_args: Any, input_data: Any, **_kwargs: Any) -> Any:
        inputs.append(input_data)
        if len(inputs) == 1:
            # The operator writes in while this turn runs; the run stops after it.
            await coordinator.steer("root", "check /admin")
            return None
        await coordinator.set_status("root", "completed")
        return None

    monkeypatch.setattr(execution, "_run_cycle", fake_cycle)
    await execution._run_until_lifecycle(
        object(),
        coordinator,
        "root",
        initial_input=[{"role": "user", "content": "task"}],
        run_config=None,  # type: ignore[arg-type]
        context={},
        max_turns=5,
        session=session,
        interactive=False,
        event_sink=None,
        hooks=None,
    )
    assert len(inputs) == 2
    assert inputs[1] == []
    assert coordinator.recovery_counts.get("root", 0) == 0
    items = await session.get_items()
    assert any("check /admin" in str(i.get("content")) for i in items)


@pytest.fixture
def client(tmp_path: Path) -> Any:
    launcher = FakeLauncher()
    app = create_app(
        tmp_path / "data", launcher=launcher, poll_seconds=3600, steer_wait_seconds=0.3
    )
    with TestClient(app) as c:
        yield c, launcher, tmp_path / "data"


def test_live_flow_and_steer_api(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c, launcher, data = client
    _configure_llm(c, monkeypatch)
    target = _target(c, _tenant(c))
    assert c.get(f"/api/targets/{target['id']}/live").json()["run_id"] is None

    run = c.post(f"/api/targets/{target['id']}/runs").json()
    live = c.get(f"/api/targets/{target['id']}/live").json()
    assert live["run_id"] == run["id"]
    assert live["ready"] is False
    assert c.post(f"/api/runs/{run['id']}/steer", json={"message": "hi"}).status_code == 409

    run_dir = seed_run_dir(data / "runs" / run["id"] / "strix_runs" / "shop_ab12")
    live = c.get(f"/api/targets/{target['id']}/live").json()
    assert live["ready"] is True
    assert live["active"] is True
    assert live["counts"]["intent"] == 4
    assert c.get(f"/api/runs/{run['id']}/flow").json()["counts"]["vuln"] == 2

    events = c.get(f"/api/runs/{run['id']}/agents/{AUTH}/events").json()
    assert events["agent"]["name"] == "Auth Specialist"

    # No engine is polling here, so the instruction stays queued in the inbox.
    r = c.post(f"/api/runs/{run['id']}/steer", json={"message": "stop at /admin", "agent_id": AUTH})
    assert r.status_code == 202
    assert r.json()["status"] == "queued"
    queued = list((run_dir / ".state" / "inbox").glob("st_*.json"))
    assert len(queued) == 1
    assert json.loads(queued[0].read_text())["agent_id"] == AUTH
    steering = c.get(f"/api/runs/{run['id']}/steer").json()
    assert [s["status"] for s in steering] == ["delivered", "queued"]
    bad = c.post(f"/api/runs/{run['id']}/steer", json={"message": "x", "agent_id": "../etc"})
    assert bad.status_code == 422

    launcher.codes[run["handle"]] = 0
    c.app.state.sync_runs()
    assert c.post(f"/api/runs/{run['id']}/steer", json={"message": "late"}).status_code == 409
    # A finished run still shows its graph.
    assert c.get(f"/api/targets/{target['id']}/live").json()["run_id"] == run["id"]
