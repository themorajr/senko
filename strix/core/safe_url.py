"""``urlsplit`` that never raises, for URLs written by a model or a target.

``urllib.parse.urlsplit`` raises ValueError on text such as ``https://[target]/login``
or an unfinished IPv6 address, and ``.port`` raises on ``https://host:PORT/``. Findings,
facts and commands are full of such text, and one of them must not break a page or a run.
"""

from __future__ import annotations

from urllib.parse import SplitResult, urlsplit


def split_url(text: str) -> SplitResult:
    """Like ``urlsplit``; an unreadable host is left out and the path is kept."""
    try:
        return urlsplit(text)
    except ValueError:
        scheme, sep, rest = text.strip().partition("://")
        if not sep:
            scheme, rest = "", text.strip().removeprefix("//")
        rest, _, fragment = rest.partition("#")
        rest, _, query = rest.partition("?")
        _host, slash, path = rest.partition("/")
        return SplitResult(scheme.lower(), "", f"/{path}" if slash else "", query, fragment)


def port_of(parts: SplitResult) -> int | None:
    """The URL's port, or None when it has none or it is not a number."""
    try:
        return parts.port
    except ValueError:
        return None


def is_readable(text: str) -> bool:
    """False when ``urlsplit`` refuses the URL, so its host is unknown."""
    try:
        urlsplit(text)
    except ValueError:
        return False
    return True
