"""Senko scope guard: block tool actions that reach hosts outside the run's scope.

The guard is configured per run by the Senko API (``SENKO_GUARD`` holds the JSON
config inline, or ``SENKO_GUARD_FILE`` points at a JSON file). Without a config
it is inactive and the engine behaves exactly like upstream Strix.

Config shape::

    {
      "template": "strict" | "domain" | "network" | "off",
      "scope": ["https://app.example.com", "example.com", "10.0.0.0/24"],
      "exclude": ["admin.example.com", "https://app.example.com/billing", "10.0.0.5"],
      "allow": ["pypi.org"]          # optional extra hosts the agent may reach
    }

Templates:

- ``strict``  only the exact hosts named in scope.
- ``domain``  scope hosts and any of their subdomains.
- ``network`` like ``domain``, and IP addresses inside scope CIDR ranges.
- ``off``     no out-of-scope check; exclusions are still enforced.

Exclusions always win. Like action approvals, this guards against a careless
agent, not a hostile one: it reads hosts out of the command text and URLs the
agent passes to tools, so it is a safety net next to the prompt, not a firewall.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit


logger = logging.getLogger(__name__)

GUARD_ENV = "SENKO_GUARD"
GUARD_FILE_ENV = "SENKO_GUARD_FILE"

TEMPLATES: dict[str, dict[str, str]] = {
    "strict": {
        "label": "Strict",
        "description": "Only the exact hosts listed in Scope. Subdomains are out of scope.",
    },
    "domain": {
        "label": "Domain + subdomains",
        "description": "Hosts in Scope and every subdomain of them.",
    },
    "network": {
        "label": "Network (CIDR)",
        "description": "Domain + subdomains, plus IP addresses inside Scope CIDR ranges.",
    },
    "off": {
        "label": "Exclude only",
        "description": "No out-of-scope blocking. Only the Exclude list is enforced.",
    },
}

# Hosts the sandbox needs for its own tooling (package installs, templates).
# They are reachable under every template unless the user excludes them.
DEFAULT_ALLOW = (
    "localhost",
    "127.0.0.1",
    "0.0.0.0",  # nosec B104 - a host name to recognize, not a bind address
    "::1",
    "pypi.org",
    "files.pythonhosted.org",
    "github.com",
    "raw.githubusercontent.com",
    "objects.githubusercontent.com",
    "registry.npmjs.org",
    "deb.debian.org",
    "http.kali.org",
)

# File names look like domains ("exploit.py"); these suffixes are never treated
# as hosts when deciding whether something is out of scope.
_FILE_SUFFIXES = frozenset(
    [
        "py",
        "sh",
        "bash",
        "zsh",
        "md",
        "txt",
        "json",
        "js",
        "mjs",
        "cjs",
        "ts",
        "tsx",
        "jsx",
        "html",
        "htm",
        "xml",
        "yaml",
        "yml",
        "php",
        "go",
        "rb",
        "pl",
        "log",
        "csv",
        "conf",
        "ini",
        "cfg",
        "zip",
        "tar",
        "gz",
        "tgz",
        "bz2",
        "xz",
        "so",
        "c",
        "h",
        "cpp",
        "hpp",
        "java",
        "kt",
        "rs",
        "swift",
        "css",
        "scss",
        "lock",
        "toml",
        "env",
        "pem",
        "key",
        "crt",
        "cer",
        "der",
        "csr",
        "out",
        "bak",
        "sql",
        "db",
        "sqlite",
        "swp",
        "pdf",
        "png",
        "jpg",
        "jpeg",
        "gif",
        "svg",
        "ico",
        "webp",
        "mp4",
        "jar",
        "war",
        "class",
        "pyc",
        "whl",
        "deb",
        "rpm",
        "apk",
        "ipa",
        "exe",
        "dll",
        "bin",
        "dat",
        "tmp",
        "old",
        "orig",
        "rst",
        "ps1",
        "bat",
        "cmd",
        "vbs",
        "asp",
        "aspx",
        "jsp",
        "cgi",
        "nse",
        "rules",
        "lst",
        "list",
        "wordlist",
        "pcap",
        "har",
        "req",
        "resp",
    ]
)

_URL_RE = re.compile(r"\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"<>`|;]+")
_IPV4_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
_HOST_RE = re.compile(
    r"(?<![\w.@/-])((?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,24})(?![\w-])"
)


@dataclass(frozen=True)
class _Rule:
    host: str | None = None
    network: ipaddress.IPv4Network | ipaddress.IPv6Network | None = None
    url_prefix: str | None = None


@dataclass
class ScopeGuard:
    template: str = "off"
    scope: list[_Rule] = field(default_factory=list)
    exclude: list[_Rule] = field(default_factory=list)
    allow: frozenset[str] = frozenset(DEFAULT_ALLOW)

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> ScopeGuard:
        template = str(config.get("template") or "off").lower()
        if template not in TEMPLATES:
            raise ValueError(f"unknown guard template: {template}")
        extra = {h.lower() for h in config.get("allow") or [] if isinstance(h, str)}
        return cls(
            template=template,
            scope=[r for v in config.get("scope") or [] if (r := parse_rule(v))],
            exclude=[r for v in config.get("exclude") or [] if (r := parse_rule(v))],
            allow=frozenset(DEFAULT_ALLOW) | frozenset(extra),
        )

    # -- matching ---------------------------------------------------------

    def _in_scope(self, host: str) -> bool:
        if host in self.allow:
            return True
        ip = _as_ip(host)
        for rule in self.scope:
            if rule.host is not None:
                if host == rule.host:
                    return True
                if self.template in ("domain", "network") and host.endswith("." + rule.host):
                    return True
            if rule.network is not None and ip is not None:
                if self.template == "network" and ip in rule.network:
                    return True
                if rule.network.num_addresses == 1 and ip in rule.network:
                    return True
        return False

    def allows_url(self, url: str) -> bool:
        """Senko asset map: is this URL in Scope and not Excluded? (no allow-list hosts)"""
        host = _url_host(url)
        if not host:
            return False
        normalized = _normalize_url(url)
        in_scope = (host not in self.allow and self._in_scope(host)) or any(
            rule.url_prefix and normalized.startswith(rule.url_prefix) for rule in self.scope
        )
        return in_scope and not self._excluded(host) and not self._excluded_url([url])

    def _excluded(self, host: str) -> str | None:
        ip = _as_ip(host)
        for rule in self.exclude:
            if rule.host is not None and (host == rule.host or host.endswith("." + rule.host)):
                return host
            if rule.network is not None and ip is not None and ip in rule.network:
                return host
        return None

    def _excluded_url(self, urls: list[str]) -> str | None:
        for rule in self.exclude:
            if rule.url_prefix is None:
                continue
            for url in urls:
                if _normalize_url(url).startswith(rule.url_prefix):
                    return url
        return None

    def check_text(self, text: str) -> str | None:
        """Return a block reason for ``text`` (a command, URL or request), or None."""
        urls = _URL_RE.findall(text)
        url_hosts = [h for u in urls if (h := _url_host(u))]
        ips = _IPV4_RE.findall(text)
        bare = [h.lower() for h in _HOST_RE.findall(text)]

        hit = self._excluded_url(urls)
        if hit:
            return f"{hit} is in the Exclude list"
        for host in {*url_hosts, *ips, *bare}:
            if self._excluded(host):
                return f"{host} is in the Exclude list"

        if self.template == "off" or not self.scope:
            return None
        candidates = {*url_hosts, *ips}
        candidates.update(h for h in bare if h.rsplit(".", 1)[-1] not in _FILE_SUFFIXES)
        for host in sorted(candidates):
            if not self._in_scope(host):
                return (
                    f"{host} is outside the authorized scope ({TEMPLATES[self.template]['label']})"
                )
        return None

    def check_code(self, code: str) -> str | None:
        """Block reason for a script's source (Senko tool library), or None.

        Code is full of dotted names that look like hosts (``requests.get``,
        ``os.path``), so only explicit URLs and IP addresses count here. Single-label
        URL hosts are placeholders in examples (``https://TARGET/path``), not targets.
        """
        urls = _URL_RE.findall(code)
        hosts = {h for u in urls if (h := _url_host(u)) and ("." in h or ":" in h)}
        hosts.update(_IPV4_RE.findall(code))
        hit = self._excluded_url(urls)
        if hit:
            return f"{hit} is in the Exclude list"
        for host in sorted(hosts):
            if self._excluded(host):
                return f"{host} is in the Exclude list"
        if self.template == "off" or not self.scope:
            return None
        for host in sorted(hosts):
            if not self._in_scope(host):
                return (
                    f"{host} (named in the script) is outside the authorized scope "
                    f"({TEMPLATES[self.template]['label']}); take hosts as arguments instead"
                )
        return None

    def check(self, tool_name: str, args: dict[str, Any]) -> str | None:
        if tool_name == "apply_patch":
            # Patches edit local files; hosts named in code are not requests.
            return None
        if tool_name == "save_tool":
            # Senko tool library: a saved script must not hard-code out-of-scope hosts.
            reason = self.check_code(str(args.get("source") or ""))
        elif tool_name == "run_tool":
            reason = self.check_text(str(args.get("args") or "")) or self.check_code(
                str(args.get("source") or "")
            )
        else:
            reason = self.check_text("\n".join(_strings(args)))
        if reason is None:
            return None
        logger.warning("scope guard blocked %s: %s", tool_name, reason)
        return (
            f"Blocked by Senko scope guard: {reason}. This action did not run. "
            "Do not retry it or reach this host another way; stay inside the authorized scope."
        )

    def prompt_context(self) -> dict[str, Any]:
        return {
            "template": self.template,
            "label": TEMPLATES[self.template]["label"],
            "description": TEMPLATES[self.template]["description"],
            "scope": [_rule_text(r) for r in self.scope],
            "exclude": [_rule_text(r) for r in self.exclude],
        }


def parse_rule(value: object) -> _Rule | None:
    text = str(value or "").strip()
    if not text or text.startswith("#"):
        return None
    if "://" in text:
        parts = urlsplit(text)
        host = (parts.hostname or "").lower()
        if not host:
            return None
        if parts.path not in ("", "/") or parts.query:
            return _Rule(host=None, url_prefix=_normalize_url(text))
        return _Rule(host=host)
    try:
        return _Rule(network=ipaddress.ip_network(text, strict=False))
    except ValueError:
        pass
    host = text.lower().removeprefix("*.").split("/", 1)[0].split(":", 1)[0]
    return _Rule(host=host) if host else None


def _rule_text(rule: _Rule) -> str:
    if rule.url_prefix:
        return rule.url_prefix
    if rule.network is not None:
        return str(rule.network)
    return rule.host or ""


def _normalize_url(url: str) -> str:
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower()
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme.lower()}://{host}{port}{parts.path or '/'}"


def _url_host(url: str) -> str | None:
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    return host.lower() if host else None


def _as_ip(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def _strings(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list | tuple):
        return [s for v in value for s in _strings(v)]
    return []


_CACHED: tuple[str, ScopeGuard | None] | None = None


def load_guard() -> ScopeGuard | None:
    """The run's guard from the environment, or None when none is configured."""
    global _CACHED  # noqa: PLW0603
    raw = os.environ.get(GUARD_ENV, "")
    path = os.environ.get(GUARD_FILE_ENV, "")
    key = f"{raw}\0{path}"
    if _CACHED is not None and _CACHED[0] == key:
        return _CACHED[1]
    guard: ScopeGuard | None = None
    try:
        if raw.strip():
            guard = ScopeGuard.from_config(json.loads(raw))
        elif path.strip():
            guard = ScopeGuard.from_config(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError) as exc:
        # A broken guard must not silently allow everything: fail closed.
        logger.error("invalid Senko scope guard config: %s", exc)  # noqa: TRY400
        guard = ScopeGuard(template="strict", scope=[], exclude=[])
        guard.scope.append(_Rule(host="invalid.senko-guard"))
    _CACHED = (key, guard)
    return guard


__all__ = ["GUARD_ENV", "GUARD_FILE_ENV", "TEMPLATES", "ScopeGuard", "load_guard", "parse_rule"]
