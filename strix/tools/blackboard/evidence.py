"""Finding evidence (v0.9.0e): snapshots of the requests that prove a finding.

When an agent files or revises a vulnerability report with ``http_exchange_ids``,
or a Sentinel gives its verdict with ``traffic_refs``, or any agent calls
``attach_evidence``, the engine fetches each named request and its response from
the sandbox proxy (Caido) right away, while they still exist, and keeps them as
immutable snapshots:

* ``<run dir>/evidence/blobs/<sha256>.json``: the request, the response and a few
  fields, named by the SHA-256 of their canonical JSON, never rewritten;
* ``<run dir>/evidence/index.jsonl``: one line per link (report or Grid finding,
  request id, role, note, agent, hash).

The Senko API copies both into its own evidence store, which outlives the run, the
traffic log and a run delete. Roles: ``baseline`` (the normal answer), ``proof``
(the request that shows the issue), ``verification`` (a Sentinel's reproduction) and
``supporting`` (anything else that helps).
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import logging
import re
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from agents import RunContextWrapper, function_tool
from pydantic import BaseModel, Field

from strix.core.hooks import ON_TOOL_RESULT_KEY
from strix.core.operator_inbox import write_json_atomic
from strix.core.traffic_log import RAW_LIMIT
from strix.core.traffic_log import enabled as traffic_enabled
from strix.report.state import get_global_report_state


if TYPE_CHECKING:
    from pathlib import Path

    from agents import Tool


logger = logging.getLogger(__name__)

EVIDENCE_DIR = "evidence"
INDEX_FILE = "index.jsonl"
BLOB_DIR = "blobs"
ROLES = ("baseline", "proof", "verification", "supporting")
MAX_REFS = 10
MISSING_PROOF = (
    "A verified verdict needs traffic_refs: the proxy request id of your reproduction "
    "(role verification) and of a baseline request (role baseline)."
)
_REPORT_TOOLS = frozenset({"create_vulnerability_report", "update_vulnerability_report"})
_VERDICT_TOOLS = frozenset({"verify_finding", "sentinel_verdict", "retest_verdict"})
_ID = re.compile(r"^\d{1,20}$")
_PENDING: set[asyncio.Task[Any]] = set()

EvidenceRole = Literal["baseline", "proof", "verification", "supporting"]


class TrafficRef(BaseModel):
    request_id: str = Field(
        description="The proxy request id (digits), as the proxy tools show it."
    )
    role: EvidenceRole = Field(
        default="proof",
        description="baseline (the normal answer), proof (shows the issue), verification "
        "(your independent reproduction) or supporting.",
    )
    note: str = Field(default="", description="One line: what this request shows.")


def evidence_dir(run_dir: Path) -> Path:
    return run_dir / EVIDENCE_DIR


def blob_hash(snapshot: dict[str, Any]) -> str:
    canonical = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _text(raw: Any) -> str:
    if raw is None:
        return ""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)
    return text[:RAW_LIMIT] + ("\n…[cut]" if len(text) > RAW_LIMIT else "")


async def _client(ctx: dict[str, Any]) -> Any:
    handle = ctx.get("caido_client")
    if handle is None:
        return None
    if hasattr(handle, "get"):
        try:
            return await handle.get()
        except Exception:  # noqa: BLE001
            return None
    return handle


async def _snapshot(client: Any, request_id: str) -> dict[str, Any] | None:
    from strix.tools.proxy import caido_api  # noqa: PLC0415
    from strix.tools.proxy.tools import call_caido  # noqa: PLC0415

    full = await call_caido(
        client, functools.partial(caido_api.get_request_with_client, request_id=request_id)
    )
    if full is None:
        return None
    req = full.request
    resp = full.response
    scheme = "https" if getattr(req, "is_tls", False) else "http"
    query = f"?{req.query}" if getattr(req, "query", "") else ""
    port = getattr(req, "port", None)
    default = port in (None, 443 if scheme == "https" else 80)
    netloc = req.host if default else f"{req.host}:{port}"
    return {
        "request_id": str(request_id),
        "method": str(getattr(req, "method", "") or ""),
        "url": f"{scheme}://{netloc}{req.path}{query}",
        "status": getattr(resp, "status_code", None) if resp is not None else None,
        "request": _text(getattr(req, "raw", None)),
        "response": _text(getattr(resp, "raw", None)) if resp is not None else "",
    }


async def capture(
    ctx: dict[str, Any],
    refs: list[dict[str, str]],
    *,
    report_id: str = "",
    finding_id: str = "",
    kind: str = "report",
) -> dict[str, Any]:
    """Snapshot each referenced request and link it; returns what was saved."""
    state = get_global_report_state()
    if state is None:
        return {"saved": 0, "errors": ["no run directory"]}
    folder = evidence_dir(state.get_run_dir())
    client = await _client(ctx)
    if client is None:
        return {"saved": 0, "errors": ["the proxy is not available"]}
    saved, errors = 0, []
    agent_id = str(ctx.get("agent_id") or "")
    coordinator = ctx.get("coordinator")
    agent = str(getattr(coordinator, "names", {}).get(agent_id, "")) if coordinator else ""
    for ref in refs[:MAX_REFS]:
        request_id = str(ref.get("request_id") or "").strip()
        if not _ID.match(request_id):
            errors.append(f"{request_id!r} is not a proxy request id")
            continue
        try:
            snap = await _snapshot(client, request_id)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"request {request_id}: {exc}")
            continue
        if snap is None:
            errors.append(f"request {request_id} is not in the proxy history")
            continue
        digest = blob_hash(snap)
        blob = folder / BLOB_DIR / f"{digest}.json"
        if not blob.exists():
            write_json_atomic(blob, snap)
        role = str(ref.get("role") or "proof")
        line = {
            "kind": kind,
            "report_id": report_id,
            "finding_id": finding_id,
            "request_id": request_id,
            "role": role if role in ROLES else "supporting",
            "note": str(ref.get("note") or "")[:500],
            "agent_id": agent_id,
            "agent": agent,
            "sha256": digest,
            "method": snap["method"],
            "url": snap["url"][:2000],
            "status": snap["status"],
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / INDEX_FILE).open("a", encoding="utf-8") as out:
            out.write(json.dumps(line, ensure_ascii=False) + "\n")
        saved += 1
    return {"saved": saved, "errors": errors}


def _later(coro: Any) -> None:
    task = asyncio.create_task(coro)
    _PENDING.add(task)
    task.add_done_callback(_PENDING.discard)


def _report_id(args: dict[str, Any], result: str) -> str:
    try:
        data = json.loads(result)
    except ValueError:
        data = {}
    if not isinstance(data, dict) or data.get("success") is False:
        return ""
    for key in ("report_id", "id", "vulnerability_id"):
        if data.get(key):
            return str(data[key])
    return str(args.get("report_id") or "")


def on_tool_result(ctx: dict[str, Any], tool: str, arguments: str, result: str) -> None:
    """Hook: snapshot the requests named by a report or a verdict once it succeeded."""
    if tool not in _REPORT_TOOLS and tool not in _VERDICT_TOOLS:
        return
    try:
        args = json.loads(arguments or "{}")
    except ValueError:
        return
    if not isinstance(args, dict):
        return
    if tool in _REPORT_TOOLS:
        ids = [str(i) for i in args.get("http_exchange_ids") or []]
        report_id = _report_id(args, result)
        if ids and report_id:
            refs = [{"request_id": i, "role": "proof"} for i in ids]
            _later(capture(ctx, refs, report_id=report_id))
        return
    if '"success": false' in result.replace("'", '"').lower():
        return
    refs = [r for r in args.get("traffic_refs") or [] if isinstance(r, dict)]
    if refs:
        for ref in refs:
            ref.setdefault("role", "verification")
        _later(
            capture(
                ctx,
                refs,
                report_id=str(args.get("report_id") or ""),
                finding_id=str(args.get("finding_id") or ""),
                kind="sentinel",
            )
        )


def install(context: dict[str, Any]) -> None:
    """Chain the evidence hook into a Senko run's root context (before other hooks)."""
    if not traffic_enabled():
        return
    previous = context.get(ON_TOOL_RESULT_KEY)

    def chained(ctx: dict[str, Any], tool: str, arguments: str, result: str) -> None:
        try:
            on_tool_result(ctx, tool, arguments, result)
        finally:
            if callable(previous):
                previous(ctx, tool, arguments, result)

    context[ON_TOOL_RESULT_KEY] = chained


@function_tool(timeout=120)
async def attach_evidence(
    ctx: RunContextWrapper,
    refs: list[TrafficRef],
    report_id: str = "",
    finding_id: str = "",
) -> str:
    """Attach recorded requests to a finding as evidence (snapshotted now, kept for the report).

    Use it after filing a report to add the baseline request (the normal answer) and
    any supporting request; the request ids you passed in http_exchange_ids are
    attached as proof automatically.

    Args:
        refs: Up to 10 requests, each with its proxy request id, role and a one-line note.
        report_id: The filed report's id (e.g. "vuln-0001").
        finding_id: Or the Grid finding id (fnd_...).
    """
    if not (report_id.strip() or finding_id.strip()):
        return json.dumps({"success": False, "error": "give the report id or Grid finding id"})
    inner: dict[str, Any] = ctx.context if isinstance(ctx.context, dict) else {}
    result = await capture(
        inner,
        [r.model_dump() for r in refs],
        report_id=report_id.strip(),
        finding_id=finding_id.strip(),
        kind="attach",
    )
    return json.dumps({"success": result["saved"] > 0, **result})


def evidence_tools() -> tuple[Tool, ...]:
    return (attach_evidence,)


__all__ = [
    "MISSING_PROOF",
    "ROLES",
    "TrafficRef",
    "attach_evidence",
    "blob_hash",
    "capture",
    "evidence_dir",
    "evidence_tools",
    "install",
]
