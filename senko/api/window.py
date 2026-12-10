"""Test windows (STEP 7C-1): a target may only be tested between two times of day.

A window is ``{"start": "23:00", "end": "03:00", "tz": "Asia/Bangkok"}``; an end
before the start crosses midnight. An empty window means "any time". Senko pauses a
run that is outside its window and resumes it when the window opens again.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
DEFAULT_TZ = "UTC"


def _minutes(value: str) -> int:
    match = _TIME.match(value.strip())
    if match is None:
        raise ValueError(f"time must be HH:MM, got {value!r}")
    return int(match.group(1)) * 60 + int(match.group(2))


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or DEFAULT_TZ)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown time zone {name!r}") from exc


def normalize_window(raw: dict[str, Any] | None) -> dict[str, str]:
    """A checked window, or ``{}`` when none is set. Raises ValueError when invalid."""
    if not raw or not (str(raw.get("start") or "").strip() or str(raw.get("end") or "").strip()):
        return {}
    start, end = str(raw.get("start") or "").strip(), str(raw.get("end") or "").strip()
    tz = str(raw.get("tz") or DEFAULT_TZ).strip()
    if _minutes(start) == _minutes(end):
        raise ValueError("the test window must not start and end at the same time")
    _zone(tz)
    return {"start": start, "end": end, "tz": tz}


def in_window(window: dict[str, Any] | None, now: datetime | None = None) -> bool:
    """True when testing is allowed now (always true without a window)."""
    if not window or not window.get("start"):
        return True
    try:
        start, end = _minutes(window["start"]), _minutes(window["end"])
        local = (now or datetime.now(UTC)).astimezone(_zone(str(window.get("tz") or "")))
    except (ValueError, KeyError):
        return True  # a broken stored window must not block testing forever
    minute = local.hour * 60 + local.minute
    if start < end:
        return start <= minute < end
    return minute >= start or minute < end


def next_open(window: dict[str, Any] | None, now: datetime | None = None) -> str | None:
    """When the window opens next (ISO time, UTC), or None when it is open / unset."""
    now = now or datetime.now(UTC)
    if in_window(window, now) or not window:
        return None
    step = now.replace(second=0, microsecond=0)
    for _ in range(24 * 60 + 1):
        step += timedelta(minutes=1)
        if in_window(window, step):
            return step.astimezone(UTC).isoformat(timespec="minutes")
    return None


def describe(window: dict[str, Any] | None) -> str:
    if not window or not window.get("start"):
        return "any time"
    return f"{window['start']}-{window['end']} ({window.get('tz') or DEFAULT_TZ})"


__all__ = ["describe", "in_window", "next_open", "normalize_window"]
