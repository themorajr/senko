"""Scoped asset map of a target (STEP 7C-2).

Built from the Blackboard of the target's mission and blackboard runs: hosts,
endpoints (method + path), parameters, technologies and services the agents recorded,
plus the findings on each endpoint. Senko tests ONE system per target, so anything
outside the target's Scope (other hosts, subdomains) or inside its Exclude list is
left out and only counted.
"""

from __future__ import annotations

import re
from typing import Any

from senko.api.findings import finding_key
from strix.core.safe_url import split_url
from strix.core.scope_guard import ScopeGuard


_URL = re.compile(r"https?://[^\s'\"<>),]+", re.IGNORECASE)
_METHOD = re.compile(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD|OPTIONS)\b")
_PATH = re.compile(r"(?<![\w:/])(/[\w\-./~%{}:@!$&'()*+,;=]*)")
_PARAMS = re.compile(r"^\s*([\w\-\[\]]+(?:\s*,\s*[\w\-\[\]]+)*)\s+(?:on|in|at)\s+", re.IGNORECASE)
MAX_IGNORED_SAMPLES = 20
DECIDED = ("verified", "false_positive")
SEVERITY_ORDER = ("critical", "high", "medium", "low", "info")


def _guard(target: dict[str, Any]) -> ScopeGuard:
    # Always strict: subdomains and other hosts of the company are not this target.
    return ScopeGuard.from_config(
        {
            "template": "strict",
            "scope": target.get("scope") or [],
            "exclude": target.get("exclude") or [],
        }
    )


def _base_url(target: dict[str, Any]) -> str | None:
    for item in target.get("scope") or []:
        text = str(item).strip()
        if not text:
            continue
        if "://" not in text:
            text = f"http://{text}"
        parts = split_url(text)
        if parts.hostname:
            return f"{parts.scheme}://{parts.netloc}"
    return None


class _Map:
    def __init__(self, target: dict[str, Any]) -> None:
        self.guard = _guard(target)
        self.base = _base_url(target)
        self.hosts: dict[str, dict[str, Any]] = {}
        self.ignored: list[str] = []
        self.ignored_count = 0
        self.accounts: dict[str, set[str]] = {}
        self.by_key: dict[tuple[str, str, str], dict[str, Any]] = {}

    def host(self, name: str) -> dict[str, Any]:
        return self.hosts.setdefault(
            name, {"host": name, "endpoints": {}, "tech": [], "services": [], "accounts": 0}
        )

    def resolve(self, text: str) -> tuple[str, str] | None:
        """(host, path) of the first URL or path in ``text``; None if out of scope."""
        match = _URL.search(text)
        if match:
            url = match.group(0).rstrip(".")
        else:
            path = _PATH.search(text)
            if path is None or self.base is None:
                return ("", "") if self.base else None
            url = self.base + path.group(1)
        if not self.guard.allows_url(url):
            self.ignore(url)
            return None
        parts = split_url(url)
        return (parts.netloc.lower(), parts.path or "/")

    def ignore(self, value: str) -> None:
        self.ignored_count += 1
        if len(self.ignored) < MAX_IGNORED_SAMPLES and value not in self.ignored:
            self.ignored.append(value)

    def endpoint(self, host: str, path: str) -> dict[str, Any]:
        endpoints: dict[str, dict[str, Any]] = self.host(host)["endpoints"]
        return endpoints.setdefault(
            path, {"path": path, "methods": [], "params": [], "findings": []}
        )

    def default_host(self) -> str | None:
        return split_url(self.base).netloc.lower() if self.base else None


def _add_unique(items: list[str], value: str, limit: int = 30) -> None:
    value = value.strip()
    if value and value not in items and len(items) < limit:
        items.append(value)


def _fact_into(amap: _Map, fact: dict[str, Any]) -> None:
    kind = str(fact.get("kind") or "")
    value = str(fact.get("value") or "")
    text = f"{value} {fact.get('detail') or ''}".strip()
    if kind in ("endpoint", "parameter", "file"):
        where = amap.resolve(value) or (amap.resolve(text) if kind == "parameter" else None)
        if where is None or not where[0]:
            return
        ep = amap.endpoint(*where)
        method = _METHOD.search(text)
        if method:
            _add_unique(ep["methods"], method.group(1))
        names = _PARAMS.match(value) if kind == "parameter" else None
        for name in names.group(1).split(",") if names else []:
            _add_unique(ep["params"], name)
        return
    if kind in ("account", "credential"):
        default = amap.default_host()
        if default:
            # Every run records the same test account again: count each one once.
            seen = amap.accounts.setdefault(default, set())
            seen.add(" ".join(value.lower().split()))
            amap.host(default)["accounts"] = len(seen)
        return
    if kind not in ("tech", "service", "host"):
        return
    where = amap.resolve(text) if (_URL.search(text) or kind == "host") else None
    host = where[0] if where and where[0] else None
    if kind == "host":
        if host:
            amap.host(host)
        return
    host = host or amap.default_host()
    if host:
        _add_unique(amap.host(host)["tech" if kind == "tech" else "services"], value)


def _finding_into(amap: _Map, finding: dict[str, Any]) -> None:
    where = amap.resolve(str(finding.get("endpoint") or ""))
    if where is None or not where[0]:
        return
    ep = amap.endpoint(*where)
    if finding.get("method"):
        _add_unique(ep["methods"], str(finding["method"]).upper())
    if finding.get("parameter"):
        _add_unique(ep["params"], str(finding["parameter"]))
    # Runs come newest first and often find the same thing again: keep the newest one,
    # but let a Sentinel's verdict from an older run stand over an unchecked repeat.
    status = finding.get("status")
    key = (*where, finding_key(finding))
    known = amap.by_key.get(key)
    if known is not None:
        if status in DECIDED and known["status"] not in DECIDED:
            known["status"] = status
        return
    entry = {
        "title": finding.get("title"),
        "severity": finding.get("severity") or "info",
        "status": status,
    }
    amap.by_key[key] = entry
    ep["findings"].append(entry)


def _rank(finding: dict[str, Any]) -> int:
    severity = finding["severity"]
    return SEVERITY_ORDER.index(severity) if severity in SEVERITY_ORDER else len(SEVERITY_ORDER)


def build_assets(
    target: dict[str, Any], facts: list[dict[str, Any]], findings: list[dict[str, Any]]
) -> dict[str, Any]:
    """The target's asset map from Blackboard facts and findings (in-scope only)."""
    amap = _Map(target)
    for fact in facts:
        _fact_into(amap, fact)
    for finding in findings:
        _finding_into(amap, finding)
    hosts = []
    for entry in sorted(amap.hosts.values(), key=lambda h: str(h["host"])):
        endpoints = sorted(entry["endpoints"].values(), key=lambda e: str(e["path"]))
        for ep in endpoints:
            ep["findings"].sort(key=_rank)
        hosts.append({**entry, "endpoints": endpoints})
    return {
        "hosts": hosts,
        "counts": {
            "hosts": len(hosts),
            "endpoints": sum(len(h["endpoints"]) for h in hosts),
            "findings": sum(len(e["findings"]) for h in hosts for e in h["endpoints"]),
        },
        "ignored": {"count": amap.ignored_count, "samples": amap.ignored},
    }


__all__ = ["build_assets"]
