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

v0.9.0f (audit M1): hosts are put in one canonical form before matching (trailing
dots dropped; decimal, hex, octal and short IPv4 forms such as ``2130706433``,
``0x7f.1`` or ``0177.0.0.1`` read as dotted IPs; ``10.0.0.5.nip.io``-style names
read as the IP they embed), host arguments of network commands are read even without
a scheme (``curl api:8080``, ``nc 2130706433 80``), and before an action runs every
named host is resolved: an address in an Exclude range, or a loopback / link-local /
metadata address behind a name the operator did not list, blocks it
(``SENKO_GUARD_RESOLVE=0`` skips the lookup).
"""

from __future__ import annotations

import concurrent.futures
import ipaddress
import json
import logging
import os
import re
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from strix.core.safe_url import is_readable, port_of, split_url


logger = logging.getLogger(__name__)

GUARD_ENV = "SENKO_GUARD"
GUARD_FILE_ENV = "SENKO_GUARD_FILE"
RESOLVE_ENV = "SENKO_GUARD_RESOLVE"
RESOLVE_TIMEOUT_S = 2.0
RESOLVE_TTL_S = 300.0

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

# Noise profiles (v0.9.0f): how loud the agents may be on the target. The prompt
# carries the rules; the guard blocks the loudest tools on a quiet target.
NOISE_PROFILES: dict[str, dict[str, Any]] = {
    "quiet": {
        "label": "Quiet",
        "description": "Production or fragile systems: slow, few requests, no brute force.",
        "rules": [
            "Keep to about 2 requests per second per host; never run parallel scans.",
            "No brute force, password spraying or large wordlists (at most ~1,000 entries).",
            "Scanners: nuclei -rl 5 -c 2 with targeted templates only; ffuf -rate 5 -t 2;"
            " nmap -T2 on the top 100 ports; sqlmap --level 1 --risk 1 --delay 1.",
            "masscan, hydra, medusa, patator, ncrack and nmap -T4/-T5 are blocked.",
        ],
    },
    "balanced": {
        "label": "Balanced",
        "description": "The default: normal testing speed with sensible rate limits.",
        "rules": [
            "Keep to about 10 requests per second per host.",
            "Scanners: nuclei -rl 50 -c 10; ffuf -rate 50; nmap -T3; sqlmap --level 2 --risk 1.",
            "Brute force only against accounts the operator gave you, with a small list.",
        ],
    },
    "aggressive": {
        "label": "Aggressive",
        "description": "Test or staging systems: tool defaults, full scans allowed.",
        "rules": [
            "Tool defaults are fine; full port scans and larger wordlists are allowed.",
            "Still no denial of service: stop a scan that slows the target down.",
        ],
    },
}
DEFAULT_NOISE = "balanced"
_LOUD_TOOLS = frozenset({"masscan", "hydra", "medusa", "patator", "ncrack", "crowbar"})
_LOUD_NMAP = re.compile(r"(?:^|\s)(?:-T\s*[45]|-T(?:aggressive|insane)|--min-rate)\b")


def noise_rules(profile: str) -> list[str]:
    return list(NOISE_PROFILES.get(profile, NOISE_PROFILES[DEFAULT_NOISE])["rules"])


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
    noise: str = DEFAULT_NOISE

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
            noise=str(config.get("noise") or DEFAULT_NOISE)
            if str(config.get("noise") or DEFAULT_NOISE) in NOISE_PROFILES
            else DEFAULT_NOISE,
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

    def excludes_url(self, url: str) -> bool:
        """Senko connection test: is this URL on the Exclude list?"""
        return bool(self._excluded(_url_host(url) or "") or self._excluded_url([url]))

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
        reason, _hosts = self._check_text(text)
        return reason

    def _too_loud(self, text: str) -> str | None:
        if self.noise != "quiet":
            return None
        for segment in re.split(r"[;&|\n]+|\$\(|`", text):
            words = segment.split()
            names = [w.rsplit("/", 1)[-1] for w in words[:3]]
            loud = next((n for n in names if n in _LOUD_TOOLS), None)
            if loud:
                return f"{loud} is too loud for this target (noise profile: Quiet)"
            if "nmap" in names and _LOUD_NMAP.search(segment):
                return "a fast nmap timing is too loud for this target (noise profile: Quiet)"
        return None

    def _check_text(self, text: str) -> tuple[str | None, set[str]]:  # noqa: PLR0911
        loud = self._too_loud(text)
        if loud:
            return loud, set()
        urls = _URL_RE.findall(text)
        url_hosts = [h for u in urls if (h := _url_host(u))]
        ips = [canonical_host(ip) for ip in _IPV4_RE.findall(text)]
        bare = [canonical_host(h) for h in _HOST_RE.findall(text)]
        commands = _command_hosts(text)

        hit = self._excluded_url(urls)
        if hit:
            return f"{hit} is in the Exclude list", set()
        for host in {*url_hosts, *ips, *bare, *commands}:
            if self._excluded(host):
                return f"{host} is in the Exclude list", set()

        candidates = {*url_hosts, *ips, *commands}
        candidates.update(h for h in bare if h.rsplit(".", 1)[-1] not in _FILE_SUFFIXES)
        if self.template == "off" or not self.scope:
            return None, candidates
        unreadable = next((u for u in urls if not is_readable(u)), None)
        if unreadable:
            return f"the host of {unreadable} cannot be read; write it out plainly", set()
        for host in sorted(candidates):
            if not self._in_scope(host):
                return (
                    f"{host} is outside the authorized scope ({TEMPLATES[self.template]['label']})",
                    set(),
                )
        return None, candidates

    def check_resolved(self, hosts: set[str]) -> str | None:
        """Dial-time check: where the named hosts really point (DNS)."""
        if not _resolve_enabled():
            return None
        for host in sorted(hosts):
            if not host or host in self.allow or _as_ip(host) is not None:
                continue
            for addr in _resolve(host):
                ip = _as_ip(addr)
                if ip is None:
                    continue
                if self._excluded(str(ip)):
                    return f"{host} resolves to {ip}, which is in the Exclude list"
                listed = any(rule.network is not None and ip in rule.network for rule in self.scope)
                if _internal(ip) and not listed:
                    return (
                        f"{host} resolves to the internal address {ip} "
                        "(loopback, link-local or cloud metadata)"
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
        hosts.update(canonical_host(ip) for ip in _IPV4_RE.findall(code))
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
            reason, hosts = self._check_text("\n".join(_strings(args)))
            if reason is None and hosts:
                reason = self.check_resolved(hosts)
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
            "noise": self.noise,
            "noise_rules": noise_rules(self.noise),
        }


def parse_rule(value: object) -> _Rule | None:  # noqa: PLR0911
    text = str(value or "").strip()
    if not text or text.startswith("#"):
        return None
    if "://" in text:
        parts = split_url(text)
        host = canonical_host(parts.hostname or "")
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
    host = canonical_host(host)
    if _as_ip(host) is not None:
        return _Rule(network=ipaddress.ip_network(host))
    return _Rule(host=host) if host else None


def _rule_text(rule: _Rule) -> str:
    if rule.url_prefix:
        return rule.url_prefix
    if rule.network is not None:
        return str(rule.network)
    return rule.host or ""


def _normalize_url(url: str) -> str:
    parts = split_url(url.strip())
    host = canonical_host(parts.hostname or "")
    port = f":{port_of(parts)}" if port_of(parts) else ""
    return f"{parts.scheme.lower()}://{host}{port}{parts.path or '/'}"


def _url_host(url: str) -> str | None:
    try:
        host = split_url(url).hostname
    except ValueError:
        return None
    return canonical_host(host) or None if host else None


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


# Wildcard DNS services that answer with the IP written in the name.
_EMBED_SUFFIXES = ("nip.io", "sslip.io", "xip.io", "traefik.me", "nip.direct")
# Names that always point at the loopback address.
_LOOPBACK_NAMES = ("localtest.me", "lvh.me", "vcap.me", "localhost.localdomain")
_EMBED_DOTTED = re.compile(r"(?:^|[.-])((?:\d{1,3}[.-]){3}\d{1,3})$")
_EMBED_HEX = re.compile(r"(?:^|[.-])([0-9a-f]{8})$")
_IP_PART = re.compile(r"^(0x[0-9a-f]+|0[0-7]*|[1-9]\d*)$")


def _ipv4_alt(host: str) -> str | None:
    """inet_aton-style IPv4 (``2130706433``, ``0x7f.1``, ``0177.0.0.1``) as dotted quad."""
    parts = host.split(".")
    if not 1 <= len(parts) <= 4 or not all(_IP_PART.match(p) for p in parts):
        return None
    try:
        nums = [
            int(p, 0) if not (p.startswith("0") and p[1:2].isdigit()) else int(p, 8) for p in parts
        ]
    except ValueError:
        return None
    *head, last = nums
    if any(n > 255 for n in head) or last >= 256 ** (5 - len(nums)):
        return None
    value = 0
    for n in head:
        value = value * 256 + n
    value = value * 256 ** (5 - len(nums)) + last
    if value > 0xFFFFFFFF:
        return None
    return str(ipaddress.IPv4Address(value))


def canonical_host(host: str) -> str:  # noqa: PLR0911
    """One spelling per host: lowercase, no trailing dot, IPs dotted, embedded IPs read."""
    text = host.strip().lower().strip("[]").rstrip(".")
    if not text:
        return text
    if _as_ip(text) is not None:
        return str(ipaddress.ip_address(text))
    alt = _ipv4_alt(text)
    if alt is not None:
        return alt
    if any(text == n or text.endswith("." + n) for n in _LOOPBACK_NAMES):
        return "127.0.0.1"
    for suffix in _EMBED_SUFFIXES:
        if text == suffix or not text.endswith("." + suffix):
            continue
        label = text[: -len(suffix) - 1]
        dotted = _EMBED_DOTTED.search(label)
        if dotted:
            ip = dotted.group(1).replace("-", ".")
            if _as_ip(ip) is not None:
                return ip
        hexed = _EMBED_HEX.search(label)
        if hexed:
            return str(ipaddress.IPv4Address(int(hexed.group(1), 16)))
    return text


# Commands whose positional arguments are hosts (read even without a scheme).
_NET_COMMANDS = frozenset(
    {
        "curl",
        "wget",
        "http",
        "https",
        "nc",
        "ncat",
        "netcat",
        "socat",
        "nmap",
        "masscan",
        "naabu",
        "ping",
        "telnet",
        "ssh",
        "ftp",
        "httpx",
        "nikto",
        "whatweb",
        "sqlmap",
        "nuclei",
        "dig",
        "nslookup",
        "host",
        "openssl",
        "testssl",
        "sslscan",
        "wafw00f",
    }
)
_CRED_FLAGS = frozenset({"-u", "--user", "-U", "--proxy-user", "--data", "-d", "-H", "--header"})
_ARG_HOST = re.compile(
    r"^(?:[\w.%+-]+@)?(\[[0-9a-f:]+\]|[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9-]+)*\.?)"
    r"(?::(\d{1,5}))?(?:/.*)?$",
    re.IGNORECASE,
)


def _command_hosts(text: str) -> set[str]:
    """Hosts named as plain arguments of network commands in shell text."""
    hosts: set[str] = set()
    for segment in re.split(r"[;&|\n]+|\$\(|`", text):
        words = [w.strip("'\"") for w in segment.split()]
        while words and (
            "=" in words[0] or words[0] in ("sudo", "timeout", "proxychains", "proxychains4")
        ):
            words.pop(0)
            while words and words[0][:1].isdigit():  # timeout 10 curl ...
                words.pop(0)
        if not words or words[0].rsplit("/", 1)[-1] not in _NET_COMMANDS:
            continue
        previous = ""
        for word in words[1:]:
            if word.startswith("-") or previous in _CRED_FLAGS or "://" in word:
                previous = word
                continue
            previous = word
            match = _ARG_HOST.match(word)
            if not match:
                continue
            name, port = match.group(1), match.group(2)
            if name.isdigit() and int(name) < 65536 and not port:
                continue  # a port number, not an IP
            dotted = "." in name.rstrip(".")
            if (
                not dotted
                and not port
                and "/" not in word
                and not name.isdigit()
                and not name.startswith("0x")
            ):
                continue  # a bare word (a file, a value), not a host
            if dotted and name.rsplit(".", 1)[-1].lower() in _FILE_SUFFIXES:
                continue
            hosts.add(canonical_host(name))
    return hosts


_RESOLVED: dict[str, tuple[float, list[str]]] = {}
_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=4, thread_name_prefix="senko-dns")


def _resolve(host: str) -> list[str]:
    """The host's addresses (cached a few minutes); [] when it does not resolve in time."""
    now = time.monotonic()
    hit = _RESOLVED.get(host)
    if hit is not None and now - hit[0] < RESOLVE_TTL_S:
        return hit[1]
    future = _POOL.submit(socket.getaddrinfo, host, None)
    try:
        infos = future.result(timeout=RESOLVE_TIMEOUT_S)
    except (OSError, concurrent.futures.TimeoutError, UnicodeError):
        infos = []
    addrs = sorted({str(info[4][0]).split("%", 1)[0] for info in infos})
    _RESOLVED[host] = (now, addrs)
    return addrs


def _resolve_enabled() -> bool:
    return os.environ.get(RESOLVE_ENV, "1").strip().lower() not in ("0", "false", "no", "off")


def _internal(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast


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


__all__ = [
    "GUARD_ENV",
    "GUARD_FILE_ENV",
    "NOISE_PROFILES",
    "TEMPLATES",
    "ScopeGuard",
    "canonical_host",
    "load_guard",
    "noise_rules",
    "parse_rule",
]
