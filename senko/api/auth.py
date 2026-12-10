"""Target Authentication: how agents log in to the target under test.

Stored per target as JSON (``targets.auth``). Public fields come back to the
browser; secret fields (password, cookies, headers, TOTP secret) are write-only:
the browser only learns whether each one is set. Secrets reach the engine in
the run's instruction file (password, cookies, headers: agents must type or
send them) or through the ``SENKO_TOTP_SECRET`` environment variable (the TOTP
secret never enters the conversation; agents call ``generate_totp``). Any
secret value that shows up in run data is masked before it is served.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from pathlib import Path

PUBLIC_FIELDS = ("login_url", "instructions", "username", "otp_mode")
SECRET_FIELDS = ("password", "cookies", "headers", "totp_secret")
OTP_MODES = ("none", "totp", "operator")
MASK = "••••••"
REDACT_FILE = ".redact.json"
_MIN_SECRET = 4
_HEADER_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]+$")


def empty_auth() -> dict[str, Any]:
    blank = dict.fromkeys((*PUBLIC_FIELDS, *SECRET_FIELDS), "")
    return {**blank, "otp_mode": "none"}


def load_auth(raw: str | None) -> dict[str, Any]:
    try:
        data = json.loads(raw or "{}")
    except json.JSONDecodeError:
        data = {}
    stored = data if isinstance(data, dict) else {}
    known = (*PUBLIC_FIELDS, *SECRET_FIELDS)
    return {**empty_auth(), **{k: stored[k] for k in known if k in stored}}


def public_auth(auth: dict[str, Any]) -> dict[str, Any]:
    """What the browser may see: public fields and a ``*_set`` flag per secret."""
    out = {k: auth.get(k) or "" for k in PUBLIC_FIELDS}
    out["otp_mode"] = auth.get("otp_mode") or "none"
    for key in SECRET_FIELDS:
        out[f"{key}_set"] = bool(auth.get(key))
    out["enabled"] = is_enabled(auth)
    return out


def is_enabled(auth: dict[str, Any]) -> bool:
    return (
        any(auth.get(k) for k in ("login_url", "instructions", "username", *SECRET_FIELDS))
        or (auth.get("otp_mode") or "none") != "none"
    )


def parse_headers(text: str) -> list[tuple[str, str]]:
    pairs = []
    for line in text.splitlines():
        if not line.strip():
            continue
        name, sep, value = line.partition(":")
        if not sep or not _HEADER_RE.match(name.strip()) or not value.strip():
            raise ValueError(line.strip())
        pairs.append((name.strip(), value.strip()))
    return pairs


def parse_cookies(text: str) -> list[tuple[str, str]]:
    """Cookies as ``name=value`` pairs, separated by ``;`` or new lines."""
    pairs = []
    for part in re.split(r"[;\n]", text):
        if not part.strip():
            continue
        name, sep, value = part.partition("=")
        if not sep or not name.strip():
            raise ValueError(part.strip())
        pairs.append((name.strip(), value.strip()))
    return pairs


def valid_totp_secret(secret: str) -> bool:
    clean = "".join(secret.split()).upper()
    if len(clean) < 16:
        return False
    try:
        base64.b32decode(clean + "=" * (-len(clean) % 8))
    except (binascii.Error, ValueError):
        return False
    return True


def merge_auth(
    stored: dict[str, Any], incoming: dict[str, Any] | None, clear: list[str]
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Apply a form submission. A secret left ``None`` keeps its stored value."""
    merged = {**empty_auth(), **stored}
    if incoming is None:
        return merged, []
    for key in PUBLIC_FIELDS:
        if incoming.get(key) is not None:
            merged[key] = str(incoming[key]).strip()
    for key in SECRET_FIELDS:
        value = incoming.get(key)
        if key in clear:
            merged[key] = ""
        elif value is not None and str(value).strip():
            merged[key] = str(value).strip()
    if key_totp := merged.get("totp_secret"):
        merged["totp_secret"] = "".join(str(key_totp).split()).upper()
    return merged, auth_problems(merged)


def auth_problems(merged: dict[str, Any]) -> list[dict[str, str]]:
    problems: list[dict[str, str]] = []
    if merged["otp_mode"] not in OTP_MODES:
        problems.append({"field": "auth.otp_mode", "message": "Pick how the agent gets an OTP."})
    if merged["login_url"] and not re.match(r"^https?://", merged["login_url"]):
        problems.append({"field": "auth.login_url", "message": "Use a full http(s):// URL."})
    try:
        parse_headers(merged["headers"])
    except ValueError as exc:
        problems.append(
            {"field": "auth.headers", "message": f"One header per line, Name: value ({exc})"}
        )
    try:
        parse_cookies(merged["cookies"])
    except ValueError as exc:
        problems.append(
            {"field": "auth.cookies", "message": f"Use name=value; name2=value2 ({exc})"}
        )
    if merged["totp_secret"] and not valid_totp_secret(merged["totp_secret"]):
        problems.append(
            {
                "field": "auth.totp_secret",
                "message": "Paste the base32 secret (16+ letters A-Z, 2-7).",
            }
        )
    if merged["otp_mode"] == "totp" and not merged["totp_secret"]:
        problems.append(
            {
                "field": "auth.totp_secret",
                "message": "Add the TOTP secret, or pick another OTP mode.",
            }
        )
    return problems


def instruction_section(auth: dict[str, Any]) -> list[str]:
    """Markdown for the run's instruction file (empty when no auth is set)."""
    if not is_enabled(auth):
        return []
    lines = ["", "## Authentication (test account provided by the operator)"]
    if auth.get("login_url"):
        lines.append(f"- Login page: {auth['login_url']}")
    if auth.get("username"):
        lines.append(f"- Username: {auth['username']}")
    if auth.get("password"):
        lines.append(f"- Password: {auth['password']}")
    if auth.get("instructions"):
        lines += ["", "Login steps from the operator:", str(auth["instructions"]).strip()]
    headers = parse_headers(auth.get("headers") or "")
    if headers:
        lines += ["", "Send these headers on every request to the target:"]
        lines += [f"- {name}: {value}" for name, value in headers]
    cookies = parse_cookies(auth.get("cookies") or "")
    if cookies:
        lines += [
            "",
            "Session cookies (already logged in): set them in the browser and on HTTP "
            "requests to the target:",
        ]
        lines += [f"- {name}={value}" for name, value in cookies]
    mode = auth.get("otp_mode") or "none"
    if mode == "totp" and auth.get("totp_secret"):
        lines += [
            "",
            "Two-factor: when the login asks for an authenticator (TOTP) code, call "
            "generate_totp and enter the code at once. You do not have the secret itself.",
        ]
    elif mode == "operator":
        lines += [
            "",
            "Two-factor: when the login asks for a one-time code (SMS / e-mail / app), "
            "trigger it, then call request_operator_input right away; the operator types it "
            "in. If nobody answers, continue with unauthenticated testing.",
        ]
    lines += [
        "",
        "Test authenticated areas with this account. Do not change its password, enable "
        "or reset its 2FA, or lock it out. Never write these credentials into reports.",
    ]
    return lines


def secret_values(auth: dict[str, Any]) -> list[str]:
    """Every secret string that must be masked in data served to the browser."""
    values = [str(auth[key]) for key in ("password", "totp_secret") if auth.get(key)]
    values += [value for _name, value in parse_cookies(auth.get("cookies") or "")]
    for _name, value in parse_headers(auth.get("headers") or ""):
        values.append(value)
        _scheme, _, token = value.partition(" ")
        if token:
            values.append(token)
    # Also the JSON-escaped form, for secrets inside JSON-encoded tool arguments.
    values += [json.dumps(v, ensure_ascii=False)[1:-1] for v in values]
    return sorted({v for v in values if len(v) >= _MIN_SECRET}, key=len, reverse=True)


def save_redactions(workdir: Path, values: list[str]) -> None:
    """Remember secrets to mask in this run's data (server side only)."""
    merged = sorted(
        {*load_redactions(workdir), *(v for v in values if len(v) >= _MIN_SECRET)},
        key=len,
        reverse=True,
    )
    if not merged:
        return
    path = workdir / REDACT_FILE
    workdir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(merged), encoding="utf-8")
    path.chmod(0o600)


def load_redactions(workdir: Path) -> list[str]:
    try:
        data = json.loads((workdir / REDACT_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [str(v) for v in data if isinstance(v, str)] if isinstance(data, list) else []


def redact(obj: Any, values: list[str]) -> Any:
    """Mask every secret value in a JSON-like structure."""
    if not values:
        return obj
    if isinstance(obj, str):
        for value in values:
            if value in obj:
                obj = obj.replace(value, MASK)
        return obj
    if isinstance(obj, dict):
        return {k: redact(v, values) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact(v, values) for v in obj]
    return obj


__all__ = [
    "OTP_MODES",
    "PUBLIC_FIELDS",
    "SECRET_FIELDS",
    "empty_auth",
    "instruction_section",
    "is_enabled",
    "load_auth",
    "load_redactions",
    "merge_auth",
    "public_auth",
    "redact",
    "save_redactions",
    "secret_values",
]
