from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from senko.api.app import create_app
from strix import skills as engine_skills


if TYPE_CHECKING:
    from pathlib import Path

    from senko.api.runs import RunSpec


class FakeLauncher:
    def __init__(self) -> None:
        self.started: list[RunSpec] = []

    def start(self, spec: RunSpec) -> str:
        self.started.append(spec)
        return "h"

    def poll(self, _handle: str) -> int | None:
        return None

    def stop(self, _handle: str) -> None:
        return None


SKILL = {
    "category": "custom",
    "name": "thai_bank_api",
    "description": "Thai bank API tests",
    "content": "# Thai bank\n\nCheck PromptPay endpoints.\n",
}


def _client(tmp_path: Path) -> tuple[TestClient, FakeLauncher]:
    launcher = FakeLauncher()
    return TestClient(create_app(tmp_path, launcher=launcher, poll_seconds=3600)), launcher


def test_custom_skill_lifecycle(tmp_path: Path) -> None:
    client, _ = _client(tmp_path)
    with client:
        assert client.post("/api/skills", json=SKILL).status_code == 201
        assert client.post("/api/skills", json=SKILL).status_code == 409
        assert client.post("/api/skills", json={**SKILL, "replace": True}).status_code == 201
        skill = client.get("/api/skills/custom/thai_bank_api").json()
        assert skill["source"] == "custom"
        assert skill["content"].startswith("---\nname: thai_bank_api\n")
        assert client.delete("/api/skills/custom/thai_bank_api").status_code == 204
        assert client.get("/api/skills").json()["custom_count"] == 0


@pytest.mark.parametrize(
    ("patch", "field"),
    [
        ({"name": "xss"}, "name"),
        ({"category": "analysis"}, "category"),
        ({"content": "---\ntemplate: jinja\n---\nbody"}, "content"),
        ({"description": "", "content": "no frontmatter"}, "description"),
    ],
)
def test_custom_skill_rejected(tmp_path: Path, patch: dict[str, Any], field: str) -> None:
    client, _ = _client(tmp_path)
    with client:
        res = client.post("/api/skills", json={**SKILL, **patch})
        assert res.status_code == 422
        assert res.json()["detail"][0]["loc"][-1] == field


def test_toggle_and_run_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    client, launcher = _client(tmp_path)
    with client:
        off = {"enabled": False}
        assert client.put("/api/skills/tooling/python/enabled", json=off).status_code == 409
        assert client.put("/api/skills/vulnerabilities/xss/enabled", json=off).status_code == 200
        assert client.delete("/api/skills/vulnerabilities/xss").status_code == 409
        client.post("/api/skills", json=SKILL)
        client.put("/api/settings/llm", json={"gateway_url": "http://gw/v1", "default_model": "m"})
        tenant = client.post("/api/tenants", json={"name": "T"}).json()
        target = client.post(
            f"/api/tenants/{tenant['id']}/targets",
            json={"name": "a", "scope": ["https://example.com"], "model": "m"},
        ).json()
        assert client.post(f"/api/targets/{target['id']}/runs").status_code == 201

    env = launcher.started[-1].env
    assert env["STRIX_DISABLED_SKILLS"] == "vulnerabilities/xss"
    assert env["STRIX_SKILLS_DIR"] == str(tmp_path.resolve() / "skills")

    monkeypatch.setenv("STRIX_SKILLS_DIR", env["STRIX_SKILLS_DIR"])
    monkeypatch.setenv("STRIX_DISABLED_SKILLS", "vulnerabilities/xss,tooling/python")
    available = engine_skills.get_available_skills()
    assert all(s["name"] != "xss" for s in available["vulnerabilities"])
    assert any(s["name"] == "thai_bank_api" and s["priority"] for s in available["custom"])
    assert engine_skills.validate_requested_skills(["xss"]) is not None
    loaded = engine_skills.load_skills(["xss", "tooling/python", "thai_bank_api"])
    assert set(loaded) == {"python", "thai_bank_api"}
