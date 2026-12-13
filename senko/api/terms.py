"""Acceptable Use Policy (AUP) acceptance.

Senko is an offensive security tool. Before anyone can start a run, the operator
must accept the Acceptable Use Policy (ACCEPTABLE_USE.md in the repository) once.
The acceptance is stored in the ``aup`` setting with its time and client address,
and every run's work folder gets a copy (``aup.json``) so each run can be traced
back to an accepted policy.

When the policy text changes in a way that matters, raise ``AUP_VERSION``: the
web UI then asks again.

``SENKO_AUP_ACCEPTED=1`` counts as acceptance for unattended setups (and the test
suite). Whoever sets it accepts the policy on behalf of everyone using that
instance.
"""

from __future__ import annotations

import os
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from senko.api.db import Store


AUP_VERSION = "2026-12-13"
SETTINGS_KEY = "aup"
ENV_ACCEPTED = "SENKO_AUP_ACCEPTED"
RUN_FILE = "aup.json"
NOT_ACCEPTED = "Accept the Acceptable Use Policy in the web UI before starting a run."


def _env_accepted() -> bool:
    return os.environ.get(ENV_ACCEPTED, "").strip().lower() in {"1", "true", "yes"}


def status(store: Store) -> dict[str, Any]:
    """Whether the current policy version is accepted, and when."""
    saved = store.get_setting(SETTINGS_KEY) or {}
    if _env_accepted():
        return {
            "version": AUP_VERSION,
            "accepted": True,
            "accepted_at": saved.get("accepted_at"),
            "env_managed": True,
        }
    current = saved.get("version") == AUP_VERSION
    return {
        "version": AUP_VERSION,
        "accepted": current,
        "accepted_at": saved.get("accepted_at") if current else None,
        "env_managed": False,
    }


def accept(store: Store, version: str, client: str) -> dict[str, Any]:
    """Record acceptance of ``version`` (it must be the current one)."""
    if version != AUP_VERSION:
        raise ValueError("The policy changed. Reload the page and read it again.")
    store.set_setting(
        SETTINGS_KEY,
        {
            "version": AUP_VERSION,
            "accepted_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "accepted_from": client,
        },
    )
    return status(store)


def run_record(store: Store) -> dict[str, Any]:
    """What a run's ``aup.json`` holds: the policy version and how it was accepted."""
    saved = store.get_setting(SETTINGS_KEY) or {}
    return {
        "policy": "ACCEPTABLE_USE.md",
        "version": AUP_VERSION,
        "accepted_at": saved.get("accepted_at"),
        "accepted_from": saved.get("accepted_from"),
        "env_managed": _env_accepted(),
    }
