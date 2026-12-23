"""Text a model or a target wrote where a URL belongs must not break pages or runs."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from fastapi.testclient import TestClient

from senko.api.app import create_app
from senko.api.board import Board, norm_endpoint
from senko.api.findings import finding_key, register
from senko.api.instruction import classify_target
from senko.api.pool import task_host
from strix.core.safe_url import port_of, split_url
from strix.core.scope_guard import ScopeGuard


if TYPE_CHECKING:
    from pathlib import Path


BAD_URLS = ("https://[target]/login", "http://[::1", "https://a.example:PORT/x")


class NoLauncher:
    def start(self, spec: Any) -> str:
        return f"fake:{spec.run_id}"

    def poll(self, _handle: str) -> int | None:
        return None

    def stop(self, _handle: str) -> None:
        return None


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("SENKO_ALLOW_NO_PASSWORD", "1")
    monkeypatch.setenv("SENKO_AUP_ACCEPTED", "1")
    return TestClient(create_app(tmp_path / "data", launcher=NoLauncher()))


def _run_with(client: TestClient, finding: dict[str, Any]) -> tuple[str, str, str]:
    store = client.app.state.store  # type: ignore[attr-defined]
    tenant = store.create_tenant({"name": "Acme"})
    created = client.post(
        f"/api/tenants/{tenant['id']}/targets", json={"scope": ["https://a.example"], "model": "m"}
    )
    assert created.status_code == 201, created.text
    target_id = created.json()["id"]
    run = store.create_run(target_id, max_turns=1, model="m", mode="mission")
    base = {"id": "vuln-0001", "title": "SQL injection", "severity": "high"}
    store.update_run(run["id"], status="completed", findings=[{**base, **finding}])
    return tenant["id"], target_id, run["id"]


@pytest.mark.parametrize("url", BAD_URLS)
def test_split_url_never_raises(url: str) -> None:
    parts = split_url(url)
    assert parts.scheme in ("http", "https")
    assert port_of(parts) is None
    assert classify_target(url) is None
    norm_endpoint(url)
    task_host(url)
    finding_key({"title": "x", "endpoint": url})


def test_split_url_keeps_the_path() -> None:
    assert split_url("https://[target]/login?next=/a#top").path == "/login"
    assert split_url("https://a.example:8443/x") == split_url("https://a.example:8443/x")


@pytest.mark.parametrize(
    "finding",
    [*({"endpoint": url} for url in BAD_URLS), {"endpoint": "/x", "cvss": "n/a"}],
)
def test_one_bad_finding_does_not_break_the_pages(
    client: TestClient, finding: dict[str, Any]
) -> None:
    tenant, target, run = _run_with(client, finding)
    board = Board(client.app.state.store)  # type: ignore[attr-defined]
    board.add_finding(run, None, title="lead", endpoint=finding["endpoint"])
    board.add_fact(run, None, kind="endpoint", value=f"GET {finding['endpoint']}")
    for path in (
        "/api/tenants",
        f"/api/tenants/{tenant}",
        f"/api/tenants/{tenant}/dashboard",
        f"/api/targets/{target}",
        f"/api/targets/{target}/findings",
        f"/api/targets/{target}/findings?view=all",
        f"/api/targets/{target}/findings.csv",
        f"/api/targets/{target}/report.html",
        f"/api/targets/{target}/assets",
        f"/api/targets/{target}/compare",
        f"/api/runs/{run}/board",
    ):
        assert client.get(path).status_code == 200, path


def test_register_sorts_a_score_that_is_not_a_number() -> None:
    runs = [
        {
            "id": "r1",
            "status": "completed",
            "created_at": "2026-12-01T00:00:00+00:00",
            "findings": [
                {"title": "a", "severity": "high", "endpoint": "/a", "cvss": "nan"},
                {"title": "b", "severity": "high", "endpoint": "/b", "cvss": 8.8},
                {"title": "c", "severity": "high", "endpoint": "/c", "cvss": "high"},
            ],
        }
    ]
    assert register(runs, ())[0]["title"] == "b"


@pytest.mark.parametrize("url", BAD_URLS)
def test_scope_guard_reads_malformed_urls(url: str) -> None:
    guard = ScopeGuard.from_config(
        {
            "template": "strict",
            "scope": ["https://a.example"],
            "exclude": ["https://a.example/billing"],
        }
    )
    reason = guard.check("exec_command", {"cmd": f"curl {url}"})
    assert (reason is None) == ("PORT" in url)  # a host nobody can read is not in scope
    guard.allows_url(url)
    guard.excludes_url(url)


def test_broken_characters_and_numbers_do_not_break_the_pages(client: TestClient) -> None:
    _, target, run = _run_with(
        client, {"title": "half \ud83d pair", "endpoint": "/x\udc00", "cvss": float("nan")}
    )
    for path in (
        f"/api/targets/{target}/findings",
        f"/api/targets/{target}/findings.csv",
        f"/api/targets/{target}/report.html",
        f"/api/targets/{target}/report.md",
        f"/api/runs/{run}",
    ):
        answer = client.get(path)
        assert answer.status_code == 200, path
        assert "NaN" not in answer.text, path
