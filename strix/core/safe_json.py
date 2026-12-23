"""JSON written by a model or copied from a target, in a form every page can send.

A cut emoji leaves half a surrogate pair (``"\\ud83d"``). JSON can carry it, UTF-8 cannot,
so one such finding made every response that listed it fail.
"""

from __future__ import annotations

import json
import re
from typing import Any


_SURROGATE_ESCAPE = re.compile(r"\\u[dD][89a-fA-F]")


def _no_number(_name: str) -> None:
    """``NaN`` and ``Infinity`` are not JSON: browsers refuse the whole answer."""


def loads_clean(text: str) -> Any:
    """``json.loads`` whose result can always be sent as UTF-8 JSON."""
    data = json.loads(text, parse_constant=_no_number)
    return json.loads(dumps_bytes(data)) if _SURROGATE_ESCAPE.search(text) else data


def dumps_bytes(data: Any) -> bytes:
    """Compact UTF-8 JSON: a character UTF-8 cannot carry becomes ``?``, ``NaN`` null."""
    try:
        text = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except ValueError:
        finite = json.loads(json.dumps(data), parse_constant=_no_number)
        text = json.dumps(finite, ensure_ascii=False, separators=(",", ":"))
    return text.encode("utf-8", "replace")


__all__ = ["dumps_bytes", "loads_clean"]
