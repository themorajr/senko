"""Secrets at rest (v0.9.0f): AES-256-GCM for stored keys and passwords.

LLM profiles (API keys), web search keys, the Discord webhook and each target's
authentication settings are sealed before they reach the database, so a database dump
or a copy of PostgreSQL holds no usable secret. Each value is bound to where it is
stored (associated data such as ``settings:llm_profiles`` or ``targets.auth:<id>``), so
a sealed value copied into another row does not open.

The key is ``SENKO_SECRET_KEY`` (base64 of 32 bytes) or, without it, the file
``<data>/secret.key``, created on first start (mode 0600). Back that file up with the
database: without it the sealed secrets cannot be read (re-enter them).

Values written before v0.9.0f are plain JSON; they are read as they are and sealed on
start (``Store.seal_existing``).
"""

from __future__ import annotations

import base64
import binascii
import logging
import os
import secrets
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


if TYPE_CHECKING:
    from pathlib import Path


logger = logging.getLogger(__name__)

KEY_ENV = "SENKO_SECRET_KEY"
KEY_FILE = "secret.key"
PREFIX = "enc:v1:"
# Settings that hold secrets; the whole JSON value is sealed.
SECRET_SETTINGS = frozenset({"llm", "llm_profiles", "web_search", "notifications"})


class SecretError(RuntimeError):
    """A sealed value could not be opened (wrong key, or it was moved or changed)."""


def _load_key(data_dir: Path) -> bytes:
    raw = os.environ.get(KEY_ENV, "").strip()
    if raw:
        try:
            key = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise SecretError(f"{KEY_ENV} is not valid base64") from exc
        if len(key) != 32:
            raise SecretError(f"{KEY_ENV} must hold 32 bytes")
        return key
    path = data_dir / KEY_FILE
    if path.is_file():
        key = base64.b64decode(path.read_text(encoding="ascii").strip())
        if len(key) != 32:
            raise SecretError(f"{path} must hold 32 bytes (base64)")
        return key
    data_dir.mkdir(parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as out:
        out.write(base64.b64encode(key).decode("ascii") + "\n")
    logger.info("created %s: back it up with the database (it opens stored secrets)", path)
    return key


class SecretBox:
    def __init__(self, key: bytes) -> None:
        self._aead = AESGCM(key)

    @classmethod
    def for_dir(cls, data_dir: Path) -> SecretBox:
        return cls(_load_key(data_dir))

    @staticmethod
    def is_sealed(value: str | None) -> bool:
        return bool(value) and str(value).startswith(PREFIX)

    def seal(self, text: str, where: str) -> str:
        nonce = secrets.token_bytes(12)
        sealed = self._aead.encrypt(nonce, text.encode("utf-8"), where.encode("utf-8"))
        return PREFIX + base64.b64encode(nonce + sealed).decode("ascii")

    def open(self, value: str, where: str) -> str:
        """The plain text of a sealed value; a value that is not sealed comes back as it is."""
        if not self.is_sealed(value):
            return value
        try:
            blob = base64.b64decode(value[len(PREFIX) :], validate=True)
            plain = self._aead.decrypt(blob[:12], blob[12:], where.encode("utf-8"))
        except (binascii.Error, ValueError, InvalidTag) as exc:
            raise SecretError(f"cannot open the secret stored in {where}") from exc
        return plain.decode("utf-8")


__all__ = ["KEY_ENV", "SECRET_SETTINGS", "SecretBox", "SecretError"]
