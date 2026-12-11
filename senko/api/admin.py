"""Admin password for the web UI and API (STEP 8).

One password protects everything under ``/api`` (except ``/api/health``, the
login endpoints and the ``/api/worker/*`` endpoints, which run containers call
with their own per-task token). It is not a user system: there is one admin.

- The password comes from ``SENKO_ADMIN_PASSWORD`` (then it cannot be changed in
  the UI), or is set in the web UI and stored as a scrypt hash in the ``admin``
  setting.
- With neither, the API is locked (v0.8.1): only the first-password form works,
  and it needs the one-time *setup token* that the server prints to its log and
  writes to ``<data>/admin-setup-token``. So nobody else who reaches the port (a
  browser tab on another site, or an agent's sandbox) can claim Senko first.
  ``SENKO_ALLOW_NO_PASSWORD=1`` restores the old open mode (local development).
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
import sys
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from senko.api.db import Store


SETTINGS_KEY = "admin"
ENV_PASSWORD = "SENKO_ADMIN_PASSWORD"  # noqa: S105  # nosec B105 - a variable name
ENV_ALLOW_OPEN = "SENKO_ALLOW_NO_PASSWORD"
SETUP_TOKEN_FILE = "admin-setup-token"  # noqa: S105  # nosec B105 - a file name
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

    def __init__(self, store: Store, data_dir: Path | str | None = None) -> None:
        self.store = store
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self._lock = threading.Lock()
        self._fails: dict[str, tuple[int, float]] = {}
        self._cache: dict[str, Any] | None = None
        self._setup_token: str | None = None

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

    @staticmethod
    def open_allowed() -> bool:
        """``SENKO_ALLOW_NO_PASSWORD=1``: no password means an open API (development only)."""
        return os.environ.get(ENV_ALLOW_OPEN, "").strip().lower() in ("1", "true", "yes")

    def setup_required(self) -> bool:
        """No password yet and open mode not allowed: the API waits for the first password."""
        return not self.enabled() and not self.open_allowed()

    def is_open(self) -> bool:
        """The API answers without a session (no password and open mode allowed)."""
        return not self.enabled() and self.open_allowed()

    # -- first-password setup token ------------------------------------------------

    def _token_path(self) -> Path | None:
        return self.data_dir / SETUP_TOKEN_FILE if self.data_dir is not None else None

    def setup_token(self) -> str:
        """The one-time token that the first-password form needs (made once per process)."""
        with self._lock:
            if self._setup_token is None:
                self._setup_token = secrets.token_urlsafe(18)
                path = self._token_path()
                if path is not None:
                    try:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(self._setup_token + "\n", encoding="utf-8")
                        path.chmod(0o600)
                    except OSError:
                        pass  # the log line below still carries it
            return self._setup_token

    def check_setup_token(self, token: str) -> bool:
        return bool(token) and hmac.compare_digest(
            token.strip().encode("utf-8"), self.setup_token().encode("utf-8")
        )

    def announce(self) -> None:
        """Print the setup token to the server log when Senko waits for its first password."""
        if not self.setup_required():
            return
        token = self.setup_token()
        where = self._token_path()
        lines = [
            "",
            "=" * 72,
            "Senko has no admin password yet. The web UI is locked until you set one.",
            f"Setup token: {token}",
        ]
        if where is not None:
            lines.append(f"(also saved in {where})")
        lines += [
            "Open the web UI, enter this token and choose a password.",
            "=" * 72,
            "",
        ]
        sys.stderr.write("\n".join(lines) + "\n")
        sys.stderr.flush()

    def _forget_setup_token(self) -> None:
        self._setup_token = None
        path = self._token_path()
        if path is not None:
            path.unlink(missing_ok=True)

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
            "authenticated": self.is_open() or (self.enabled() and self.valid(token)),
            "setup_required": self.setup_required(),
            "open_allowed": self.open_allowed(),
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
            self._forget_setup_token()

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
        if not token or token.count(".") != 2 or not token.isascii():
            return False
        expires, nonce, sig = token.split(".")
        want = hmac.new(self._secret(), f"{expires}.{nonce}".encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig.encode(), want.encode()):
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


__all__ = [
    "COOKIE",
    "ENV_ALLOW_OPEN",
    "AdminAuth",
    "AdminError",
    "hash_password",
    "needs_login",
    "verify_hash",
]
