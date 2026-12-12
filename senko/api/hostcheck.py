"""Host and Origin checks (v0.9.0f, audit M4).

DNS rebinding: a web page on ``evil.example`` can point its own name at 127.0.0.1 and
then talk to a Senko bound to localhost as if it were same-origin. The browser still
sends ``Host: evil.example``, so Senko answers only Host names it knows: IP literals,
``localhost`` (and ``*.localhost``), the compose service name ``api``, the host of the
public URL (``SENKO_PUBLIC_URL``) and any name in ``SENKO_ALLOWED_HOSTS``
(comma-separated; ``*`` turns the check off).

Cross-site requests: a state-changing request (POST, PUT, PATCH, DELETE) whose
``Origin`` names another host, or that the browser marks ``Sec-Fetch-Site:
cross-site``, is refused. This also covers body-less form posts while no admin password
is set. Run containers (``/api/worker/``) are not browsers and are not checked here.
"""

from __future__ import annotations

import ipaddress
import os
import time
from typing import TYPE_CHECKING
from urllib.parse import urlsplit


if TYPE_CHECKING:
    from collections.abc import Callable


ALLOWED_ENV = "SENKO_ALLOWED_HOSTS"
PUBLIC_URL_ENV = "SENKO_PUBLIC_URL"
BUILTIN_HOSTS = frozenset({"localhost", "api", "testserver", "host.docker.internal"})
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
WORKER_PREFIX = "/api/worker/"


def host_name(value: str) -> str:
    """``Host`` header -> lowercase name without port or brackets."""
    text = value.strip().lower()
    if text.startswith("["):
        return text[1 : text.find("]")] if "]" in text else text.strip("[]")
    if text.count(":") == 1:
        text = text.rsplit(":", 1)[0]
    return text.rstrip(".")


def _is_ip(name: str) -> bool:
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


class HostPolicy:
    def __init__(
        self, extra: list[str] | None = None, live: Callable[[], list[str]] | None = None
    ) -> None:
        """``live``: names read again every 30 s (the public URL set in the web UI)."""
        self._live = live
        self._live_names: frozenset[str] = frozenset()
        self._live_at = 0.0
        raw = os.environ.get(ALLOWED_ENV, "")
        names = {host_name(n) for n in raw.split(",") if n.strip()}
        public = os.environ.get(PUBLIC_URL_ENV, "").strip()
        if public:
            names.add(host_name(urlsplit(public).netloc))
        names.update(host_name(n) for n in extra or [] if n)
        self.open = "*" in names
        self.names = frozenset(names | BUILTIN_HOSTS)

    def allows_host(self, header: str | None) -> bool:
        if self.open:
            return True
        name = host_name(header or "")
        if not name:
            return False
        return (
            _is_ip(name)
            or name in self.names
            or name.endswith(".localhost")
            or name in self._live_hosts()
        )

    def _live_hosts(self) -> frozenset[str]:
        if self._live is None:
            return frozenset()
        now = time.monotonic()
        if now - self._live_at > 30:
            self._live_at = now
            try:
                self._live_names = frozenset(host_name(n) for n in self._live() if n)
            except Exception:  # noqa: BLE001 - a broken setting must not lock the UI
                self._live_names = frozenset()
        return self._live_names

    def cross_site(
        self, method: str, path: str, host: str | None, origin: str | None, site: str | None
    ) -> bool:
        """True for a state-changing browser request from another site."""
        if method.upper() not in UNSAFE_METHODS or path.startswith(WORKER_PREFIX):
            return False
        if (site or "").lower() == "cross-site":
            return True
        if not origin:
            return False
        if origin == "null":
            return True
        named = host_name(urlsplit(origin).netloc)
        # Same host, or a name the operator listed (a reverse proxy may rewrite Host).
        return (
            named != host_name(host or "")
            and named not in self.names
            and named not in self._live_hosts()
        )


__all__ = ["ALLOWED_ENV", "HostPolicy", "host_name"]
