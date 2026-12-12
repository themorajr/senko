"""Senko Traffic page: copy the sandbox proxy history into the run dir.

Every HTTP(S) request the agents send from the sandbox (terminal, browser,
proxy repeater) passes through the Caido sidecar. The sandbox is removed when
the run ends, so a headless run started by Senko (``SENKO_TRAFFIC=1``) copies
the history while it runs:

- ``<run dir>/traffic.jsonl``: one line per request (method, host, path, query,
  status, sizes, timings) plus the byte offset of its raw data.
- ``<run dir>/traffic_raw.jsonl``: the raw request and response of each line,
  each cut at ``RAW_LIMIT`` bytes.

Caido numbers requests from 1 in each sandbox. A resumed run gets a new sandbox,
so every line carries ``seq`` (which engine start recorded it) and the line id is
``<seq>-<caido id>``.

Past ``max_entries()`` lines per run (``SENKO_TRAFFIC_MAX``, default 200 000, 0 = no
cap) new requests are no longer written, but they are still counted by status class
in the state file (``dropped``), so the Traffic page keeps showing the real total.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import logging
import os
from datetime import UTC
from typing import TYPE_CHECKING, Any


if TYPE_CHECKING:
    from pathlib import Path


logger = logging.getLogger(__name__)

ENV = "SENKO_TRAFFIC"
INDEX_FILE = "traffic.jsonl"
RAW_FILE = "traffic_raw.jsonl"
STATE_FILE = "traffic.json"
POLL_SECONDS = 4.0
PAGE = 100
RAW_PER_POLL = 60
RAW_LIMIT = 32 * 1024
MAX_ENV = "SENKO_TRAFFIC_MAX"
MAX_ENTRIES = 200_000


def enabled() -> bool:
    return os.environ.get(ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def max_entries() -> int:
    """Lines written per run; 0 = no cap. ``SENKO_TRAFFIC_MAX`` overrides the default."""
    raw = os.environ.get(MAX_ENV, "").strip()
    try:
        value = int(raw) if raw else MAX_ENTRIES
    except ValueError:
        value = MAX_ENTRIES
    return max(0, value)


def status_class(status: Any) -> str:
    try:
        code = int(status)
    except (TypeError, ValueError):
        return "none"
    return f"{code // 100}xx" if 100 <= code < 600 else "none"


def _iso(moment: Any) -> str | None:
    """Caido's times are UTC: give naive ones an offset so browsers don't read them as local."""
    if moment is None:
        return None
    if getattr(moment, "tzinfo", "") is None:
        moment = moment.replace(tzinfo=UTC)
    return str(moment.isoformat())


def _text(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        data = raw[:RAW_LIMIT]
        text = data.decode("utf-8", errors="replace")
        return text + ("\n…[cut]" if len(raw) > RAW_LIMIT else "")
    text = str(raw)
    return text[:RAW_LIMIT] + ("\n…[cut]" if len(text) > RAW_LIMIT else "")


class TrafficRecorder:
    """Appends new proxy requests to the run dir; one instance per engine start."""

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        self.index = run_dir / INDEX_FILE
        self.raw = run_dir / RAW_FILE
        state_path = run_dir / ".state" / STATE_FILE
        state: dict[str, Any] = {}
        with contextlib.suppress(OSError, ValueError):
            state = json.loads(state_path.read_text(encoding="utf-8"))
        self.seq = int(state.get("seq") or 0) + 1
        self.count = int(state.get("count") or 0)
        dropped = state.get("dropped")
        self.dropped: dict[str, int] = (
            {str(k): int(v) for k, v in dropped.items()} if isinstance(dropped, dict) else {}
        )
        self.cap = max_entries()
        self.last_id = 0
        self._state_path = state_path
        self._save_state()

    def _save_state(self) -> None:
        with contextlib.suppress(OSError):
            self._state_path.parent.mkdir(parents=True, exist_ok=True)
            self._state_path.write_text(
                json.dumps({"seq": self.seq, "count": self.count, "dropped": self.dropped}),
                encoding="utf-8",
            )

    async def poll(self, client: Any) -> int:
        """Record the requests newer than the last one seen. Returns how many."""
        # Lazy: the Senko API imports this module for its file names only.
        from strix.tools.proxy import caido_api  # noqa: PLC0415
        from strix.tools.proxy.tools import call_caido  # noqa: PLC0415

        flt = f"row.id.gt:{self.last_id}" if self.last_id else None
        connection = await call_caido(
            client,
            lambda c: caido_api.list_requests_with_client(
                c, httpql_filter=flt, first=PAGE, sort_by="timestamp", sort_order="asc"
            ),
        )
        rows: list[dict[str, Any]] = []
        raws = 0
        seen = 0
        dropped = 0
        for edge in connection.edges:
            req = edge.node.request
            resp = edge.node.response
            try:
                caido_id = int(req.id)
            except (TypeError, ValueError):
                continue
            self.last_id = max(self.last_id, caido_id)
            seen += 1
            if self.cap and self.count + len(rows) >= self.cap:
                # Over the cap: count it (by status class) so the total stays right.
                key = status_class(resp.status_code if resp is not None else None)
                self.dropped[key] = self.dropped.get(key, 0) + 1
                dropped += 1
                continue
            row: dict[str, Any] = {
                "id": f"{self.seq}-{caido_id}",
                "seq": self.seq,
                "at": _iso(req.created_at),
                "method": req.method,
                "scheme": "https" if req.is_tls else "http",
                "host": req.host,
                "port": req.port,
                "path": req.path,
                "query": req.query or "",
                "source": str(getattr(req, "source", "") or ""),
                "status": resp.status_code if resp is not None else None,
                "length": resp.length if resp is not None else None,
                "ms": (resp.roundtrip_time or None) if resp is not None else None,
            }
            if raws < RAW_PER_POLL:
                raws += 1
                with contextlib.suppress(Exception):
                    full = await call_caido(
                        client,
                        functools.partial(caido_api.get_request_with_client, request_id=req.id),
                    )
                    if full is not None:
                        row["_raw"] = {
                            "request": _text(full.request.raw),
                            "response": _text(full.response.raw) if full.response else "",
                        }
            rows.append(row)
        if rows:
            self._write(rows)
        elif dropped:
            self._save_state()
        return seen

    def _write(self, rows: list[dict[str, Any]]) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        with self.raw.open("ab") as raw_out, self.index.open("a", encoding="utf-8") as out:
            for row in rows:
                raw = row.pop("_raw", None)
                if raw is not None:
                    blob = (json.dumps(raw, ensure_ascii=False) + "\n").encode("utf-8")
                    row["raw_at"] = raw_out.tell()
                    row["raw_len"] = len(blob)
                    raw_out.write(blob)
                out.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.count += len(rows)
        self._save_state()


async def watch_traffic(scan_id: str, run_dir: Path, *, interval: float = POLL_SECONDS) -> None:
    """Poll the sandbox proxy of ``scan_id`` until cancelled."""
    from strix.runtime import session_manager  # noqa: PLC0415

    recorder = TrafficRecorder(run_dir)
    client: Any = None
    while True:
        await asyncio.sleep(interval)
        try:
            if client is None:
                bundle = session_manager.cached_bundle(scan_id)
                handle = (bundle or {}).get("caido_client")
                if handle is None:
                    continue
                client = await handle.get() if hasattr(handle, "get") else handle
            # Drain a backlog quickly, then go back to polling.
            while await recorder.poll(client) >= PAGE:
                await asyncio.sleep(0)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - never let the recorder stop the scan
            logger.debug("traffic poll failed", exc_info=True)
            client = None


__all__ = [
    "ENV",
    "INDEX_FILE",
    "MAX_ENV",
    "RAW_FILE",
    "STATE_FILE",
    "TrafficRecorder",
    "enabled",
    "max_entries",
    "status_class",
    "watch_traffic",
]
