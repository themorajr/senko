from __future__ import annotations

import json
import sqlite3
import time
from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from senko.api import llm as llm_module
from senko.api.app import create_app
from senko.api.db import Store
from senko.api.instruction import parse_instruction


if TYPE_CHECKING:
    from pathlib import Path

    from senko.api.runs import RunSpec


class FakeLauncher:
    def __init__(self) -> None:
        self.started: list[RunSpec] = []
        self.codes: dict[str, int | None] = {}
        self.stopped: list[str] = []

    def start(self, spec: RunSpec) -> str:
        spec.workdir.mkdir(parents=True, exist_ok=True)
        for name, content in spec.files.items():
            (spec.workdir / name).write_text(content, encoding="utf-8")
        self.started.append(spec)
        handle = f"fake:{spec.run_id}"
        self.codes[handle] = None
        return handle

    def poll(self, handle: str) -> int | None:
        return self.codes.get(handle)

    def stop(self, handle: str) -> None:
        self.stopped.append(handle)
        self.codes[handle] = 130


class _Resp:
    def __init__(self, status: int, payload: Any) -> None:
        self.status_code = status
        self._payload = payload

    def json(self) -> Any:
        return self._payload


@pytest.fixture
def client(tmp_path: Path) -> tuple[TestClient, FakeLauncher, Path]:
    launcher = FakeLauncher()
    app = create_app(tmp_path / "data", launcher=launcher, poll_seconds=3600)
    with TestClient(app) as c:
        yield c, launcher, tmp_path / "data"


def _configure_llm(c: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_get(url: str, headers: dict[str, str], **_kwargs: Any) -> _Resp:
        seen.update(url=url, headers=headers)
        return _Resp(200, {"data": [{"id": "gpt-x"}, {"id": "claude-y"}]})

    monkeypatch.setattr(llm_module.requests, "get", fake_get)
    r = c.put(
        "/api/settings/llm",
        json={
            "gateway_url": "https://gw.example/v1",
            "api_key": "sk-secret-1234",
            "thinking_level": "medium",
        },
    )
    assert r.status_code == 200
    r = c.post("/api/settings/llm/fetch-models", json={})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["models"] == ["claude-y", "gpt-x"]
    assert seen["url"] == "https://gw.example/v1/models"
    assert seen["headers"]["Authorization"] == "Bearer sk-secret-1234"


def test_llm_settings_never_return_the_key(
    client: tuple[TestClient, FakeLauncher, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    c, _, _ = client
    _configure_llm(c, monkeypatch)
    body = c.get("/api/settings/llm").json()
    assert "api_key" not in body
    assert body["api_key_set"] is True
    assert body["api_key_hint"] == "…1234"
    assert body["default_model"] == "claude-y"
    # Saving without api_key keeps the stored key.
    c.put("/api/settings/llm", json={"gateway_url": "https://gw.example/v1"})
    assert c.get("/api/settings/llm").json()["api_key_set"] is True


def test_fetch_models_reports_gateway_errors(
    client: tuple[TestClient, FakeLauncher, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    c, _, _ = client
    monkeypatch.setattr(llm_module.requests, "get", lambda *_a, **_k: _Resp(401, {}))
    r = c.post(
        "/api/settings/llm/fetch-models",
        json={"gateway_url": "https://gw.example", "api_key": "bad"},
    )
    assert r.status_code == 502
    assert "rejected" in r.json()["detail"]


def test_parse_instruction_sections() -> None:
    parsed = parse_instruction(
        "Pentest the shop.\n"
        "Scope:\n- https://shop.example.com\n- api.example.com\n"
        "Exclude: admin.example.com, 10.0.0.5\n"
        "Guard: domain\nRun level: X-High\nGoal: get admin access\nModel: gpt-x\n"
    )
    assert parsed["scope"] == ["https://shop.example.com", "api.example.com"]
    assert parsed["exclude"] == ["admin.example.com", "10.0.0.5"]
    assert parsed["guard_template"] == "domain"
    assert parsed["run_level"] == "xhigh"
    assert parsed["goal"] == "get admin access"
    assert parsed["model"] == "gpt-x"
    assert parsed["notes"] == "Pentest the shop."


def test_parse_endpoint_validates(client: tuple[TestClient, FakeLauncher, Path]) -> None:
    c, _, _ = client
    r = c.post("/api/instructions/parse", json={"text": "Scope: not a host!\nRun: xhigh\nModel: m"})
    fields = {p["field"] for p in r.json()["problems"]}
    assert {"scope", "goal"} <= fields


def _tenant(c: TestClient, name: str = "Kaolat Inc") -> str:
    r = c.post("/api/tenants", json={"name": name})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def test_target_validation(client: tuple[TestClient, FakeLauncher, Path]) -> None:
    c, _, _ = client
    tid = _tenant(c)
    url = f"/api/tenants/{tid}/targets"
    r = c.post(url, json={"scope": ["10.0.0.0/24"], "run_level": "high", "model": "m"})
    assert r.status_code == 422
    r = c.post(url, json={"scope": ["a.test"], "exclude": ["a.test"], "model": "m"})
    assert r.status_code == 422
    # Several assets need the Bulk box.
    r = c.post(url, json={"scope": ["a.test", "b.test"], "model": "m"})
    assert r.status_code == 422
    assert any("Bulk" in p["message"] for p in r.json()["detail"])
    r = c.post(url, json={"scope": ["a.test", "b.test"], "model": "m", "bulk": True})
    assert r.status_code == 201
    assert r.json()["name"] == "a.test"
    assert r.json()["bulk"] is True
    assert c.post("/api/tenants/tnt_missing/targets", json={"scope": ["a.test"]}).status_code == 404


def test_tenants_are_isolated(client: tuple[TestClient, FakeLauncher, Path]) -> None:
    c, _, _ = client
    a, b = _tenant(c, "Alpha"), _tenant(c, "Beta")
    c.post(f"/api/tenants/{a}/targets", json={"scope": ["a.test"], "model": "m"})
    c.post(f"/api/tenants/{b}/targets", json={"scope": ["b.test"], "model": "m"})
    names = [t["name"] for t in c.get(f"/api/tenants/{a}/targets").json()]
    assert names == ["a.test"]
    tenants = {t["name"]: t for t in c.get("/api/tenants").json()}
    assert tenants["Alpha"]["target_count"] == 1
    assert c.delete(f"/api/tenants/{b}").status_code == 204
    assert [t["name"] for t in c.get("/api/tenants").json()] == ["Alpha"]


def _target(c: TestClient, tid: str, **extra: Any) -> dict[str, Any]:
    body = {"scope": ["app.example.com"], "model": "gpt-x", **extra}
    r = c.post(f"/api/tenants/{tid}/targets", json=body)
    assert r.status_code == 201, r.text
    return dict(r.json())


def test_create_target_and_run_builds_engine_command(
    client: tuple[TestClient, FakeLauncher, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    c, launcher, data = client
    _configure_llm(c, monkeypatch)
    tid = _tenant(c)
    target = _target(
        c,
        tid,
        name="Shop",
        scope=["https://shop.example.com", "10.0.0.0/24"],
        exclude=["https://shop.example.com/billing"],
        guard_template="network",
        run_level="low",
        bulk=True,
    )

    r = c.post(f"/api/targets/{target['id']}/runs")
    assert r.status_code == 201, r.text
    run = r.json()
    assert run["status"] == "running"
    assert run["max_turns"] == 150
    # One run at a time per target.
    assert c.post(f"/api/targets/{target['id']}/runs").status_code == 409

    spec = launcher.started[0]
    assert spec.argv[spec.argv.index("--max-turns") + 1] == "150"
    assert spec.argv.count("--target") == 1  # the CIDR range is guard-only
    assert spec.env["STRIX_LLM"] == "openai/gpt-x"
    assert spec.env["LLM_API_BASE"] == "https://gw.example/v1"
    assert spec.env["STRIX_REASONING_EFFORT"] == "medium"
    guard = json.loads((spec.workdir / "guard.json").read_text())
    assert guard["template"] == "network"
    assert guard["exclude"] == ["https://shop.example.com/billing"]
    instruction = (spec.workdir / "instruction.md").read_text()
    assert "Exclude (never touch)" in instruction
    assert "Client: Kaolat Inc" in instruction

    # Engine output appears -> run_name and findings are picked up; exit -> status.
    run_dir = data / "runs" / run["id"] / "strix_runs" / "shop_ab12"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(json.dumps({"status": "completed"}), encoding="utf-8")
    vulns = [
        {
            "id": "v1",
            "title": "SQLi",
            "severity": "critical",
            "timestamp": "2026-12-09 10:00:00 UTC",
        },
        {"id": "v2", "title": "XSS", "severity": "MEDIUM", "description": "long text"},
    ]
    (run_dir / "vulnerabilities.json").write_text(json.dumps(vulns), encoding="utf-8")
    launcher.codes[run["handle"]] = 0
    c.app.state.sync_runs()
    run = c.get(f"/api/runs/{run['id']}").json()
    assert run["status"] == "completed"
    assert run["run_name"] == "shop_ab12"
    assert [f["severity"] for f in run["findings"]] == ["critical", "medium"]
    assert "description" not in run["findings"][1]
    assert c.get(f"/api/runs/{run['id']}/data/summary").json()["status"] == "completed"
    full = c.get(f"/api/runs/{run['id']}/findings/v2").json()
    assert full["description"] == "long text"

    detail = c.get(f"/api/targets/{target['id']}").json()
    assert detail["severity"]["critical"] == 1
    assert detail["tenant_name"] == "Kaolat Inc"
    assert len(c.get(f"/api/targets/{target['id']}/findings").json()["findings"]) == 2

    dash = c.get(f"/api/tenants/{tid}/dashboard").json()
    assert dash["severity"] == {"critical": 1, "high": 0, "medium": 1, "low": 0, "info": 0}
    assert dash["targets_by_risk"][0]["name"] == "Shop"
    assert len(dash["timeline"]) == 30
    assert dash["recent_findings"][0]["title"] == "SQLi"
    assert dash["tenant"]["finding_count"] == 2


def test_xhigh_requires_goal_and_stop(
    client: tuple[TestClient, FakeLauncher, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    c, launcher, _ = client
    _configure_llm(c, monkeypatch)
    tid = _tenant(c)
    url = f"/api/tenants/{tid}/targets"
    base = {"scope": ["app.example.com"], "run_level": "xhigh", "model": "gpt-x"}
    assert c.post(url, json=base).status_code == 422
    target = c.post(url, json={**base, "goal": "read /etc/passwd"}).json()
    run = c.post(f"/api/targets/{target['id']}/runs").json()
    assert "Goal" in (launcher.started[0].workdir / "instruction.md").read_text()
    r = c.post(f"/api/runs/{run['id']}/stop")
    assert r.json()["status"] == "stopping"
    for _ in range(50):
        if launcher.stopped:
            break
        time.sleep(0.01)
    c.app.state.sync_runs()
    assert c.get(f"/api/runs/{run['id']}").json()["status"] == "stopped"


def test_run_needs_llm_settings(client: tuple[TestClient, FakeLauncher, Path]) -> None:
    c, _, _ = client
    target = _target(c, _tenant(c), model="m")
    assert c.post(f"/api/targets/{target['id']}/runs").status_code == 422


def test_v2_database_is_migrated(tmp_path: Path) -> None:
    path = tmp_path / "senko.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE projects (id TEXT PRIMARY KEY, tenant_id TEXT, name TEXT, scope TEXT,"
        " exclude_list TEXT, guard_template TEXT, run_level TEXT, goal TEXT, model TEXT,"
        " notes TEXT, created_at TEXT);"
        "CREATE TABLE runs (id TEXT PRIMARY KEY, project_id TEXT, status TEXT, max_turns INT,"
        " model TEXT, run_name TEXT, handle TEXT, exit_code INT, error TEXT, created_at TEXT,"
        " started_at TEXT, ended_at TEXT);"
        "INSERT INTO projects VALUES ('prj_1', NULL, 'Old', '[\"a.test\"]', '[]', 'strict',"
        " 'med', NULL, 'm', NULL, '2026-12-01T00:00:00+00:00');"
        "INSERT INTO runs VALUES ('run_1', 'prj_1', 'completed', 250, 'm', NULL, NULL, 0, NULL,"
        " '2026-12-01T00:00:00+00:00', NULL, NULL);"
    )
    conn.commit()
    conn.close()
    store = Store(path)
    [tenant] = store.list_tenants()
    assert tenant["name"] == "Default"
    [target] = store.list_targets(tenant["id"])
    assert target["id"] == "prj_1"
    assert store.list_runs(target_id="prj_1")[0]["findings"] == []
    store.close()
