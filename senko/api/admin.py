"""Admin password for the web UI and API (STEP 8).

One password protects everything under ``/api`` (except ``/api/health``, the
login endpoints and the ``/api/worker/*`` endpoints, which run containers call
with their own per-task token). It is not a user system: there is one admin.

- The password comes from ``SENKO_ADMIN_PASSWORD`` (then it cannot be changed in
  the UI), or is set on the Security page and stored as a scrypt hash in the
  ``admin`` setting. With neither, Senko stays open and the UI warns about it.
- A login sets an HttpOnly, SameSite=Strict cookie holding an HMAC-signed expiry
  (``SENKO_SESSION_HOURS``, default 12). Changing or removing the password rotates
  the signing key, which signs every browser out.
- Wrong passwords are slowed down per client address: after 5 failures the
  address waits 30 s, doubling up to 15 minutes.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import threading
import time
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from senko.api.db import Store


SETTINGS_KEY = "admin"
ENV_PASSWORD = "SENKO_ADMIN_PASSWORD"  # noqa: S105  # nosec B105 - a variable name
COOKIE = "senko_session"
MIN_LENGTH = 10
MAX_LENGTH = 200
OPEN_PATHS = ("/api/health", "/api/auth/")
WORKER_PREFIX = "/api/worker/"

_SCRYPT = {"n": 2**14, "r": 8, "p": 1}
_FREE_TRIES = 5
_BASE_LOCK = 30.0
_MAX_LOCK = 900.0


class AdminError(ValueError):
    """A password that cannot be accepted (shown to the operator)."""


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, dklen=32, **_SCRYPT)
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${salt.hex()}${digest.hex()}"


def verify_hash(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, digest = stored.split("$")
        if kind != "scrypt":
            return False
        got = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(digest) // 2,
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got.hex(), digest)


def session_hours() -> float:
    try:
        return max(0.25, min(float(os.environ.get("SENKO_SESSION_HOURS", "12")), 24 * 30))
    except ValueError:
        return 12.0


class AdminAuth:
    """Password check, session cookies and login throttling."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self._lock = threading.Lock()
        self._fails: dict[str, tuple[int, float]] = {}
        self._cache: dict[str, Any] | None = None

    # -- configuration -------------------------------------------------------

    def _setting(self) -> dict[str, Any]:
        # Read on every API call (middleware): keep it in memory, this process writes it.
        if self._cache is None:
            value = self.store.get_setting(SETTINGS_KEY, {})
            self._cache = value if isinstance(value, dict) else {}
        return self._cache

    def _save(self, value: dict[str, Any]) -> None:
        self.store.set_setting(SETTINGS_KEY, value)
        self._cache = value

    @staticmethod
    def env_password() -> str:
        return os.environ.get(ENV_PASSWORD, "")

    def enabled(self) -> bool:
        return bool(self.env_password() or self._setting().get("hash"))

    def _secret(self) -> bytes:
        with self._lock:
            setting = self._setting()
            if not setting.get("secret"):
                self._save({**setting, "secret": secrets.token_hex(32)})
                setting = self._setting()
            return bytes.fromhex(setting["secret"])

    def status(self, token: str | None) -> dict[str, Any]:
        setting = self._setting()
        return {
            "enabled": self.enabled(),
            "authenticated": not self.enabled() or self.valid(token),
            "env_managed": bool(self.env_password()),
            "set_at": setting.get("set_at"),
            "session_hours": session_hours(),
            "min_length": MIN_LENGTH,
        }

    # -- password --------------------------------------------------------------

    def check(self, password: str) -> bool:
        env = self.env_password()
        if env:
            return hmac.compare_digest(password.encode("utf-8"), env.encode("utf-8"))
        stored = self._setting().get("hash")
        return bool(stored) and verify_hash(password, str(stored))

    def set_password(self, new: str) -> None:
        if self.env_password():
            raise AdminError(f"The password is set by {ENV_PASSWORD}; change it there.")
        if len(new) < MIN_LENGTH:
            raise AdminError(f"Use at least {MIN_LENGTH} characters.")
        if len(new) > MAX_LENGTH:
            raise AdminError(f"Use at most {MAX_LENGTH} characters.")
        with self._lock:
            self._save(
                {
                    "hash": hash_password(new),
                    "secret": secrets.token_hex(32),  # signs everyone out
                    "set_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                }
            )

    def clear_password(self) -> None:
        if self.env_password():
            raise AdminError(f"The password is set by {ENV_PASSWORD}; remove it there.")
        with self._lock:
            self._save({"secret": secrets.token_hex(32)})

    # -- sessions ---------------------------------------------------------------

    def issue(self) -> str:
        expires = int(time.time() + session_hours() * 3600)
        body = f"{expires}.{secrets.token_hex(8)}"
        sig = hmac.new(self._secret(), body.encode(), hashlib.sha256).hexdigest()
        return f"{body}.{sig}"

    def valid(self, token: str | None) -> bool:
        if not token or token.count(".") != 2:
            return False
        expires, nonce, sig = token.split(".")
        want = hmac.new(self._secret(), f"{expires}.{nonce}".encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, want):
            return False
        try:
            return int(expires) > time.time()
        except ValueError:
            return False

    # -- throttling ---------------------------------------------------------------

    def wait_seconds(self, client: str) -> float:
        with self._lock:
            fails, until = self._fails.get(client, (0, 0.0))
        return max(0.0, until - time.monotonic()) if fails >= _FREE_TRIES else 0.0

    def failed(self, client: str) -> None:
        with self._lock:
            fails, _ = self._fails.get(client, (0, 0.0))
            fails += 1
            lock = 0.0
            if fails >= _FREE_TRIES:
                lock = min(_BASE_LOCK * 2 ** (fails - _FREE_TRIES), _MAX_LOCK)
            self._fails[client] = (fails, time.monotonic() + lock)
            if len(self._fails) > 10_000:  # never grow without bound
                self._fails.clear()

    def succeeded(self, client: str) -> None:
        with self._lock:
            self._fails.pop(client, None)


def needs_login(path: str) -> bool:
    """Whether a request path is behind the admin password."""
    if not path.startswith("/api/"):
        return False  # the SPA and its assets load; the API calls behind them are checked
    if path.startswith(WORKER_PREFIX):
        return False  # run containers authenticate with their own task token
    return not any(path == p or (p.endswith("/") and path.startswith(p)) for p in OPEN_PATHS)


__all__ = ["COOKIE", "AdminAuth", "AdminError", "hash_password", "needs_login", "verify_hash"]
