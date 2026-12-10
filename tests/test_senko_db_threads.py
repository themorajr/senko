from __future__ import annotations

import threading
from typing import TYPE_CHECKING

from senko.api.db import Store


if TYPE_CHECKING:
    from pathlib import Path


def test_reads_while_the_poller_writes(tmp_path: Path) -> None:
    """Request threads read while the run poller writes findings (shared connection)."""
    store = Store(tmp_path / "senko.db")
    tenant = store.create_tenant({"name": "ECOP"})
    target = store.create_target(
        tenant["id"],
        {
            "name": "testfire",
            "scope": ["http://altoro.testfire.net/"],
            "exclude": [],
            "guard_template": "strict",
            "run_level": "low",
            "goal": None,
            "model": "m",
            "notes": None,
            "bulk": False,
        },
    )
    run = store.create_run(target["id"], max_turns=1, model="m")
    errors: list[BaseException] = []
    done = threading.Event()

    def write() -> None:
        for i in range(400):
            store.update_run(run["id"], findings=[{"id": str(i), "severity": "low"}] * 20)
        done.set()

    def read() -> None:
        while not done.is_set():
            try:
                assert store.get_target(target["id"]) is not None
                assert len(store.list_runs(target_id=target["id"])) == 1
                assert store.get_tenant(tenant["id"]) is not None
            except BaseException as exc:  # noqa: BLE001 - collected and reported below
                errors.append(exc)
                return

    threads = [threading.Thread(target=write)] + [threading.Thread(target=read) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert not errors, errors[:3]
