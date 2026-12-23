"""One look at a target from where a scan runs: name lookup, connection, page, picture.

Runs as a script in a throwaway container of the tool sandbox image
(``python3 -c <this file>``, see ``conntest.py``), so it may only use the standard
library and must not import anything from Senko. Input: JSON in ``SENKO_PROBE``
(``target``, ``exclude``, ``loopback_host``). Output: one line,
``RESULT_MARK`` + JSON.

It sends one page request (redirects followed) and, when a browser is installed,
loads the page once more to take a picture. No model is called.
"""

from __future__ import annotations

import base64
import contextlib
import fnmatch
import html
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import subprocess  # nosec B404 - the browser is started with an argv list, never a shell
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit


RESULT_MARK = "SENKO_RESULT:"
CONNECT_SECONDS = 6
HTTP_SECONDS = 12
BROWSER_SECONDS = 25
MAX_BODY = 512_000
MAX_IMAGE = 4_000_000
WINDOW = "1280,800"
WEB_PORTS = (443, 80)
# Only for an IP address without a scheme: it may not be a web server at all.
HOST_PORTS = (8443, 8080, 22, 445, 3389)
BROWSERS = ("chromium", "chromium-browser", "google-chrome", "chrome")
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


class ExcludedError(Exception):
    """A redirect points at a host on the target's Exclude list."""


def is_loopback(host: str) -> bool:
    name = host.lower().strip("[]")
    if name in ("localhost", "0.0.0.0"):  # nosec B104 - matched, not bound
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def with_host(url: str, host: str) -> str:
    parts = urlsplit(url)
    netloc = f"[{host}]" if ":" in host else host
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit(parts._replace(netloc=netloc))


def base_url(host: str, port: int) -> str:
    scheme = "https" if port in (443, 8443) else "http"
    name = f"[{host}]" if ":" in host else host
    return f"{scheme}://{name}/" if port in WEB_PORTS else f"{scheme}://{name}:{port}/"


def excluded(url: str, patterns: list[str]) -> bool:
    """``patterns``: host names (``*`` allowed) and URL prefixes from the Exclude list."""
    host = (urlsplit(url).hostname or "").lower()
    return any(
        url.lower().startswith(p.lower()) if "://" in p else fnmatch.fnmatch(host, p.lower())
        for p in patterns
    )


def try_port(host: str, port: int) -> str:
    """``open``, or why the connection failed: ``refused`` / ``timeout`` / ``unreachable``."""
    try:
        socket.create_connection((host, port), timeout=CONNECT_SECONDS).close()
    except ConnectionRefusedError:
        return "refused"
    except TimeoutError:
        return "timeout"
    except OSError:
        return "unreachable"
    return "open"


def lenient_tls() -> ssl.SSLContext:
    """Accept any certificate and old TLS versions: a lab target is still reachable."""
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with contextlib.suppress(ssl.SSLError, ValueError):
        context.minimum_version = ssl.TLSVersion.TLSv1
        context.set_ciphers("ALL:@SECLEVEL=0")
    return context


def fetch(url: str, user_agent: str, exclude: list[str], context: ssl.SSLContext) -> dict[str, Any]:
    class Redirects(urllib.request.HTTPRedirectHandler):
        def redirect_request(
            self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str
        ) -> Any:
            if excluded(newurl, exclude):
                raise ExcludedError(newurl)
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context), Redirects
    )
    request = urllib.request.Request(  # noqa: S310 - http(s) only, checked by the caller
        url, headers={"User-Agent": user_agent, "Accept": "text/html,*/*;q=0.8"}
    )
    started = time.monotonic()
    try:
        response = opener.open(request, timeout=HTTP_SECONDS)
    except urllib.error.HTTPError as error:  # an answer all the same (401, 404, 503 ...)
        response = error
    with response:
        elapsed = round((time.monotonic() - started) * 1000)
        body = b""
        with contextlib.suppress(OSError):
            body = response.read(MAX_BODY)
        charset = response.headers.get_content_charset() or "utf-8"
        return {
            "status": response.status,
            "final_url": response.geturl(),
            "ms": elapsed,
            "server": str(response.headers.get("Server") or "")[:120],
            "content_type": response.headers.get_content_type(),
            "title": page_title(body, charset),
        }


def page_title(body: bytes, charset: str) -> str:
    try:
        text = body.decode(charset, "replace")
    except LookupError:
        text = body.decode("utf-8", "replace")
    match = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
    return " ".join(html.unescape(match.group(1)).split())[:200] if match else ""


def load_page(url: str, user_agent: str, exclude: list[str]) -> dict[str, Any]:
    """The page's answer, or ``{"error": ...}``. A bad certificate is reported, not fatal."""
    tls = ""
    for context in (ssl.create_default_context(), lenient_tls()):
        try:
            return {**fetch(url, user_agent, exclude, context), "tls": tls}
        except ExcludedError as exc:
            return {"error": "excluded", "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001 - URLError, http.client errors, bad URLs
            reason = getattr(exc, "reason", exc)
            if tls or not isinstance(reason, ssl.SSLError):
                return {"error": "http", "detail": describe(reason)}
            tls = getattr(reason, "verify_message", "") or describe(reason)
    return {"error": "http", "detail": tls}


def describe(exc: Any) -> str:
    text = str(exc).strip()
    return (text or type(exc).__name__)[:300]


def find_browser() -> str | None:
    named = os.environ.get("AGENT_BROWSER_EXECUTABLE_PATH", "")
    if named and Path(named).exists():
        return named
    return next((path for name in BROWSERS if (path := shutil.which(name))), None)


def picture(url: str, user_agent: str, exclude: list[str], *, bad_tls: bool) -> dict[str, Any]:
    """A picture of the page as the browser draws it (JPEG, base64), or why there is none."""
    browser = find_browser()
    if browser is None:
        return {"image_error": "no browser installed here"}
    with tempfile.TemporaryDirectory(prefix="senko-probe-") as folder:
        shot = Path(folder) / "page.jpeg"
        argv = [
            browser,
            "--headless=new",
            # The page is untrusted: the container around it is the boundary.
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            "--disable-extensions",
            "--disable-background-networking",
            "--no-first-run",
            "--no-proxy-server",
            "--hide-scrollbars",
            "--mute-audio",
            f"--user-data-dir={folder}/profile",
            f"--user-agent={user_agent}",
            f"--window-size={WINDOW}",
            "--timeout=12000",
            "--virtual-time-budget=6000",
            f"--screenshot={shot}",
        ]
        if bad_tls:
            argv.append("--ignore-certificate-errors")
        hosts = [name for name in exclude if "://" not in name]
        if hosts:  # the page may embed something from an excluded host: never load it
            rules = ", ".join(f"MAP {name} ~NOTFOUND" for name in hosts)
            argv.append(f"--host-resolver-rules={rules}")
        try:
            subprocess.run(  # noqa: S603  # nosec B603
                [*argv, url],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=BROWSER_SECONDS,
                check=False,
                env={**os.environ, "HOME": folder},
            )
        except subprocess.TimeoutExpired:
            pass  # the picture may still be there
        except OSError as exc:
            return {"image_error": describe(exc)}
        try:
            data = shot.read_bytes()
        except OSError:
            return {"image_error": "the browser did not finish the page in time"}
    if not data or len(data) > MAX_IMAGE:
        return {"image_error": "the picture is empty or too large"}
    return {"image": base64.b64encode(data).decode("ascii")}


def candidates(target: str, loopback_host: str) -> tuple[str, list[int], str]:
    """Host, ports to try and the URL (empty: made from the first open web port)."""
    if "://" in target:
        parts = urlsplit(target)
        host = parts.hostname or ""
        port = parts.port or (443 if parts.scheme == "https" else 80)
        if loopback_host and is_loopback(host):
            return loopback_host, [port], with_host(target, loopback_host)
        return host, [port], target
    host = target.strip("[]")
    ports = [*WEB_PORTS, *HOST_PORTS] if is_ip(host) else list(WEB_PORTS)
    if loopback_host and is_loopback(host):
        host = loopback_host
    return host, ports, ""


def probe(target: str, exclude: list[str], loopback_host: str) -> dict[str, Any]:
    host, ports, url = candidates(target, loopback_host)
    result: dict[str, Any] = {
        "state": "unreachable",  # page | open | unreachable
        "host": host,
        "addresses": [],
        "ports": {},
        "url": url,
    }
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        return {**result, "reason": "dns", "detail": describe(exc)}
    result["addresses"] = list(dict.fromkeys(str(info[4][0]) for info in infos))[:6]

    with ThreadPoolExecutor(max_workers=len(ports)) as threads:
        states = dict(zip(ports, threads.map(lambda p: try_port(host, p), ports), strict=True))
    result["ports"] = {str(port): state for port, state in states.items()}
    opened = [port for port, state in states.items() if state == "open"]
    if not opened:
        found = set(states.values())
        reason = next(r for r in ("refused", "timeout", "unreachable") if r in found)
        return {**result, "reason": reason}

    user_agent = os.environ.get("AGENT_BROWSER_USER_AGENT") or USER_AGENT
    web = [p for p in opened if p in (*WEB_PORTS, 8443, 8080)]
    page: dict[str, Any] = {"error": "not_web"}
    for tried in [url] if url else [base_url(host, port) for port in web]:
        page = load_page(tried, user_agent, exclude)
        result["url"] = tried
        if "error" not in page:
            break
    if "error" in page:
        reason, detail = page["error"], page.get("detail", "")
        return {**result, "state": "open", "reason": reason, "detail": detail}
    shot = picture(result["url"], user_agent, exclude, bad_tls=bool(page["tls"]))
    return {**result, **page, **shot, "state": "page"}


def main() -> None:
    given = json.loads(os.environ["SENKO_PROBE"])
    result = probe(
        str(given["target"]),
        [str(name) for name in given.get("exclude") or []],
        str(given.get("loopback_host") or ""),
    )
    sys.stdout.write(f"{RESULT_MARK}{json.dumps(result)}\n")


if __name__ == "__main__":
    main()
