"""Test connection buttons: Ping - Pong for an LLM profile, and a look at a target.

Both run where a scan runs, because that is what has to work:

- the LLM ping is made by the engine's own model code (``strix/llm/ping.py``), in the worker
  image with ``SENKO_LAUNCHER=docker``;
- the target probe (``target_probe.py``) runs in the tool sandbox image on the sandbox's
  network, so a target only the web server can reach does not pass. No LLM is used.

Without Docker (``senko serve`` on its own) both run as a child process of the API.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import subprocess  # nosec B404 - argv lists only, never a shell
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from senko.api import target_probe
from senko.api.auth import redact
from senko.api.docker_launcher import DockerLauncher, reach_host
from senko.api.instruction import classify_target
from senko.api.llm import engine_env
from strix.core.scope_guard import ScopeGuard, parse_rule


if TYPE_CHECKING:
    from senko.api.runs import Launcher


logger = logging.getLogger(__name__)

PING_TIMEOUT = 100  # the ping gives up after 60 s; the rest is start-up
PROBE_TIMEOUT = 100
MAX_AT_ONCE = 3
DOCKER_HOST_NAME = "host.docker.internal"
_slots = threading.BoundedSemaphore(MAX_AT_ONCE)


class CheckError(Exception):
    """The test itself could not run (as opposed to a test that found a problem)."""


def _run(
    runner: Launcher, argv: list[str], env: dict[str, str], *, sandbox: bool, timeout: int
) -> dict[str, Any]:
    with _slots:
        try:
            if isinstance(runner, DockerLauncher):
                output = runner.run_check(argv, env, sandbox=sandbox, timeout=timeout)
            else:
                output = subprocess.run(  # noqa: S603  # nosec B603
                    [sys.executable, *argv[1:]],
                    env={**os.environ, **env},
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    timeout=timeout,
                    check=False,
                ).stdout.decode("utf-8", "replace")
        except Exception as exc:
            logger.warning("connection test could not run", exc_info=True)
            if isinstance(exc, RuntimeError):  # written for the operator
                raise CheckError(str(exc)) from exc
            if "timeout" in type(exc).__name__.lower() or "timed out" in str(exc).lower():
                raise CheckError(f"The test did not finish within {timeout} seconds.") from exc
            raise CheckError(f"The test could not start: {type(exc).__name__}: {exc}") from exc
    for line in reversed(output.splitlines()):
        if line.startswith(target_probe.RESULT_MARK):
            result = json.loads(line.removeprefix(target_probe.RESULT_MARK))
            if isinstance(result, dict):
                return result
    tail = "\n".join(output.strip().splitlines()[-5:])
    if "No module named strix.llm.ping" in tail:
        raise CheckError(
            "The worker image is older than this version. Rebuild the images with: "
            "docker compose --profile build build"
        )
    raise CheckError(f"The test ended without a result. {tail}".strip())


# -- LLM --------------------------------------------------------------------------


def _llm_problem(result: dict[str, Any], model: str) -> str:
    """What to do about a failed ping, in one or two sentences."""
    status = result.get("status")
    kind = str(result.get("error_type") or "")
    by_status = {
        400: "The gateway refused the request. Check the model, thinking level and routing.",
        401: "The gateway rejected the API key.",
        402: "The account is out of credit.",
        403: "The API key may not use this gateway or model.",
        404: f"The gateway does not know the model {model}, or the gateway URL is wrong.",
        429: "The gateway is limiting requests, or the quota is used up. Try again in a minute.",
    }
    if status in by_status:
        return by_status[status]
    if "missing credentials" in str(result.get("detail") or "").lower():
        return "This profile has no API key. A gateway without keys still needs any text here."
    if "timeout" in kind.lower():
        return "The model did not answer in time."
    if isinstance(status, int) and status >= 500:
        # LiteLLM also gives 500 to an address that does not answer.
        return "The gateway or the model behind it did not answer properly. Check the gateway URL."
    if "connection" in kind.lower():
        return "Could not reach the gateway. Check the gateway URL."
    return "The model did not answer."


def ping_llm(runner: Launcher, settings: dict[str, Any], model: str) -> dict[str, Any]:
    """One tiny request on this profile, sent as a run would send it."""
    env = engine_env(settings, model)
    in_docker = isinstance(runner, DockerLauncher)
    if in_docker and env.get("LLM_API_BASE"):
        env["LLM_API_BASE"] = reach_host(env["LLM_API_BASE"])
    env["STRIX_TELEMETRY"] = "0"
    argv = ["python", "-m", "strix.llm.ping"]
    key = str(settings.get("api_key") or "")
    try:
        result = _run(runner, argv, env, sandbox=False, timeout=PING_TIMEOUT)
    except CheckError as exc:
        raise CheckError(str(redact(str(exc), [key] if key else []))) from exc
    result["model"] = model
    if not result.get("ok"):
        result["message"] = _llm_problem(result, model)
    cleaned: dict[str, Any] = redact(result, [key] if key else [])
    return cleaned


# -- target -----------------------------------------------------------------------


def exclude_patterns(exclude: list[str]) -> list[str]:
    """The Exclude list as host names and URL prefixes the probe script understands."""
    out: list[str] = []
    for value in exclude:
        rule = parse_rule(value)
        if rule is None:
            continue
        if rule.url_prefix:
            out.append(rule.url_prefix)
        elif rule.host:
            out += [rule.host, f"*.{rule.host}"]
        elif rule.network is not None and rule.network.num_addresses == 1:
            out.append(str(rule.network.network_address))
    return out


def target_problem(target: str, exclude: list[str]) -> str | None:
    """Why this target cannot be tested, or None."""
    kind = classify_target(target)
    if kind is None:
        return f"Not a URL, domain or IP address: {target}"
    if kind == "cidr":
        return "An address range cannot be tested. Test one address in it."
    if target.startswith("*."):
        return "A wildcard cannot be tested. Test one host name."
    url = target if "://" in target else target_probe.base_url(target, 443)
    if ScopeGuard.from_config({"exclude": exclude}).excludes_url(url):
        return "This target is on the Exclude list, so it was not contacted."
    return None


def _ip_of(target: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    host = urlsplit(target if "://" in target else target_probe.base_url(target, 443)).hostname
    try:
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        return []
    return [] if ip.is_loopback or ip.is_unspecified else [ip]


def _page_text(status: int) -> tuple[str, str]:
    if status in (401, 403, 407, 429):
        return "warn", (
            f"Reached, but it answered HTTP {status}. It may need a login, "
            "or something in front of it blocks scanners."
        )
    if status >= 500:
        return "warn", f"Reached, but the server answered HTTP {status}."
    return "ok", f"Reached. The page answered HTTP {status}."


def _probe_text(result: dict[str, Any]) -> tuple[str, str]:
    """``(level, message)``: ok / warn / fail, and what it means for a scan."""
    ports = result.get("ports") or {}
    reason = str(result.get("reason") or "")
    if result["state"] == "page":
        return _page_text(int(result.get("status") or 0))
    if result["state"] == "open":
        opened = ", ".join(port for port, state in ports.items() if state == "open")
        level = "ok" if reason == "not_web" else "warn"
        texts = {
            "not_web": f"Reached: port {opened} is open. There is no web page to show.",
            "excluded": "Reached, but it redirects to something on the Exclude list.",
        }
        fallback = f"Port {opened} is open, but it did not answer with a web page."
        return level, texts.get(reason, fallback)
    tried = ", ".join(ports)
    texts = {
        "dns": f"The name {result.get('host')} cannot be found from the scan network.",
        "refused": f"The connection was refused on port {tried}. Is the service running there?",
        "timeout": f"No answer on port {tried}. A firewall may block it, or the address is wrong.",
        "unreachable": "There is no route to this address from the scan network.",
    }
    return "fail", texts.get(reason, "The target did not answer.")


def probe_target(runner: Launcher, target: str, exclude: list[str]) -> dict[str, Any]:
    """Can a scan reach this target? With a small picture of the page when there is one."""
    in_docker = isinstance(runner, DockerLauncher)
    if isinstance(runner, DockerLauncher):
        try:
            runner.check_addresses(_ip_of(target))
        except RuntimeError as exc:  # another Docker network swallows this address
            return {
                "target": target,
                "level": "fail",
                "message": str(exc),
                "state": "unreachable",
                "from": "sandbox",
            }
    given = {
        "target": target,
        "exclude": exclude_patterns(exclude),
        # The engine points a localhost target at the Docker host; so does the probe.
        "loopback_host": DOCKER_HOST_NAME if in_docker else "",
    }
    script = Path(target_probe.__file__).read_text(encoding="utf-8")
    result = _run(
        runner,
        ["python3", "-c", script],
        {"SENKO_PROBE": json.dumps(given)},
        sandbox=True,
        timeout=PROBE_TIMEOUT,
    )
    level, message = _probe_text(result)
    return {
        **result,
        "target": target,
        "level": level,
        "message": message,
        "from": "sandbox" if in_docker else "server",
    }
