from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from strix.agents.prompt import render_scope_prompt
from strix.core import scope_guard
from strix.core.action_approvals import check_action
from strix.core.scope_guard import ScopeGuard, load_guard


if TYPE_CHECKING:
    from pathlib import Path


def _guard(template: str, scope: list[str], exclude: list[str] | None = None) -> ScopeGuard:
    return ScopeGuard.from_config({"template": template, "scope": scope, "exclude": exclude or []})


def test_strict_allows_only_exact_hosts() -> None:
    guard = _guard("strict", ["https://app.example.com"])
    assert guard.check_text("curl -s https://app.example.com/login") is None
    assert guard.check_text("nmap -p80 app.example.com") is None
    reason = guard.check_text("curl https://api.example.com/v1")
    assert reason is not None
    assert "api.example.com" in reason


def test_domain_allows_subdomains_but_not_lookalikes() -> None:
    guard = _guard("domain", ["example.com"])
    assert guard.check_text("httpx -u https://api.example.com") is None
    assert guard.check_text("curl https://example.com.evil.net/") is not None
    assert guard.check_text("curl https://notexample.com/") is not None


def test_network_allows_ips_in_cidr() -> None:
    guard = _guard("network", ["10.0.0.0/24", "corp.local"])
    assert guard.check_text("nmap 10.0.0.15") is None
    assert guard.check_text("nmap 10.0.1.15") is not None


def test_exclude_wins_over_scope_and_off_template() -> None:
    guard = _guard(
        "domain",
        ["example.com"],
        ["admin.example.com", "https://example.com/billing", "10.0.0.5"],
    )
    assert "Exclude" in (guard.check_text("curl https://admin.example.com/") or "")
    assert "Exclude" in (guard.check_text("curl https://example.com/billing/invoices") or "")
    assert guard.check_text("curl https://example.com/shop") is None

    off = _guard("off", [], ["10.0.0.5"])
    assert off.check_text("curl https://anything.test/") is None
    assert off.check_text("nmap 10.0.0.5") is not None


def test_file_names_and_tooling_hosts_are_not_treated_as_targets() -> None:
    guard = _guard("strict", ["app.example.com"])
    assert guard.check_text("python3 exploit.py && cat report.md") is None
    assert guard.check_text("pip install requests  # from pypi.org") is None
    assert guard.check_text("curl http://127.0.0.1:8080/") is None


def test_check_flattens_nested_arguments_and_skips_patches() -> None:
    guard = _guard("strict", ["app.example.com"])
    blocked = guard.check("call_mcp", {"arguments": {"url": "https://other.test/x"}})
    assert blocked is not None
    assert blocked.startswith("Blocked by Senko scope guard")
    assert guard.check("apply_patch", {"input": "url = 'https://other.test'"}) is None


def test_unknown_template_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown guard template"):
        ScopeGuard.from_config({"template": "yolo"})


def test_load_guard_from_env_and_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scope_guard, "_CACHED", None)
    monkeypatch.delenv(scope_guard.GUARD_ENV, raising=False)
    monkeypatch.delenv(scope_guard.GUARD_FILE_ENV, raising=False)
    assert load_guard() is None

    path = tmp_path / "guard.json"
    path.write_text(json.dumps({"template": "strict", "scope": ["a.test"]}), encoding="utf-8")
    monkeypatch.setenv(scope_guard.GUARD_FILE_ENV, str(path))
    guard = load_guard()
    assert guard is not None
    assert guard.template == "strict"

    monkeypatch.setenv(
        scope_guard.GUARD_ENV, json.dumps({"template": "off", "exclude": ["x.test"]})
    )
    guard = load_guard()
    assert guard is not None
    assert guard.template == "off"


def test_broken_config_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scope_guard, "_CACHED", None)
    monkeypatch.setenv(scope_guard.GUARD_ENV, "{not json")
    guard = load_guard()
    assert guard is not None
    assert guard.check_text("curl https://example.com/") is not None


async def test_check_action_applies_guard_without_approvals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scope_guard, "_CACHED", None)
    monkeypatch.setenv(
        scope_guard.GUARD_ENV, json.dumps({"template": "strict", "scope": ["app.example.com"]})
    )
    blocked = await check_action(None, "exec_command", {"cmd": "curl https://evil.test/"})
    assert blocked is not None
    assert (
        await check_action(None, "exec_command", {"cmd": "curl https://app.example.com/"}) is None
    )


def test_scope_prompt_switches_to_hard_boundary_with_guard() -> None:
    guard = _guard("domain", ["example.com"], ["admin.example.com"])
    text = render_scope_prompt(
        {
            "authorized_targets": [{"type": "web_application", "value": "https://example.com"}],
            "guard": guard.prompt_context(),
        }
    )
    assert "hard boundary" in text
    assert "admin.example.com" in text
    assert "not a ceiling" not in text

    upstream = render_scope_prompt({"authorized_targets": []})
    assert "not a ceiling" in upstream
