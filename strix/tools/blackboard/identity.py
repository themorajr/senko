"""diff_identity: replay one captured request as several identities and compare (v0.9.0g).

Broken access control (IDOR / BOLA) is the bug class models most often miss or
over-claim: they send one request as a second user, eyeball a 200 and call it a win.
This tool makes the comparison mechanical. It takes a request from the proxy history,
replays it once per identity (the owner, another user, nobody), each time with that
identity's headers and cookies in place of the captured credentials, and returns a
side-by-side comparison: status, length, body similarity, JSON fields that differ and
a hint per identity. Each replay lands in the proxy history, so its request id can be
passed as a traffic_ref when the finding is filed.
"""

from __future__ import annotations

import asyncio
import difflib
import functools
import hashlib
import json
import logging
from typing import TYPE_CHECKING, Any

from agents import RunContextWrapper, function_tool
from pydantic import BaseModel, Field


if TYPE_CHECKING:
    from agents import Tool


logger = logging.getLogger(__name__)

MAX_IDENTITIES = 4
_COMPARE_CHARS = 20_000
_SAME = 0.95
_DENIED = frozenset({401, 403, 404, 405, 410})
_ID_FIELDS = ("id", "uuid", "user_id", "userid", "owner", "owner_id", "account", "email")


class Identity(BaseModel):
    name: str = Field(description="Label, e.g. 'owner', 'user_b', 'anonymous'.")
    headers: dict[str, str] = Field(
        default_factory=dict,
        description="Headers for this identity, e.g. {'Authorization': 'Bearer ...'}.",
    )
    cookies: dict[str, str] = Field(
        default_factory=dict, description="Cookies for this identity, e.g. {'session': '...'}."
    )
    keep_captured_auth: bool = Field(
        default=False,
        description="Keep the captured request's own credentials (true for the owner as captured).",
    )


def _strip_auth(headers: dict[str, str]) -> dict[str, str]:
    from strix.tools.proxy.tools import _CREDENTIAL_HEADER_RE  # noqa: PLC0415

    return {k: v for k, v in headers.items() if not _CREDENTIAL_HEADER_RE.search(k)}


def _split_response(raw: bytes | None) -> tuple[int | None, dict[str, str], bytes]:
    if not raw:
        return None, {}, b""
    head, _, body = raw.partition(b"\r\n\r\n")
    lines = head.decode("iso-8859-1", errors="replace").split("\r\n")
    parts = lines[0].split(" ", 2) if lines else []
    status = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else None
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            key, value = line.split(":", 1)
            headers[key.strip().lower()] = value.strip()
    return status, headers, body


def _flatten(value: Any, prefix: str = "", depth: int = 0) -> dict[str, str]:
    """JSON -> {path: scalar} to depth 4; lists contribute their first 20 items."""
    out: dict[str, str] = {}
    if depth > 4:
        return out
    if isinstance(value, dict):
        for key, item in list(value.items())[:200]:
            out.update(_flatten(item, f"{prefix}.{key}" if prefix else str(key), depth + 1))
    elif isinstance(value, list):
        for index, item in enumerate(value[:20]):
            out.update(_flatten(item, f"{prefix}[{index}]", depth + 1))
    else:
        out[prefix or "$"] = json.dumps(value, ensure_ascii=False)[:200]
    return out


def _json(body: bytes) -> dict[str, str] | None:
    try:
        return _flatten(json.loads(body.decode("utf-8")))
    except (ValueError, UnicodeDecodeError):
        return None


def _similarity(left: bytes, right: bytes) -> float:
    if left == right:
        return 1.0
    a = left[:_COMPARE_CHARS].decode("utf-8", errors="replace")
    b = right[:_COMPARE_CHARS].decode("utf-8", errors="replace")
    matcher = difflib.SequenceMatcher(None, a, b, autojunk=True)
    if matcher.real_quick_ratio() < _SAME or matcher.quick_ratio() < _SAME:
        return round(matcher.quick_ratio(), 3)
    return round(matcher.ratio(), 3)


def _hint(status: int | None, base_status: int | None, similarity: float) -> str:
    if status is None:
        return "no_response"
    if status in _DENIED or 300 <= status < 400:
        return "denied: the server refused or redirected this identity"
    if 200 <= status < 300 and base_status is not None and 200 <= base_status < 300:
        if similarity >= _SAME:
            return (
                "same_data: this identity got the reference identity's response. Broken "
                "access control IF it must not see that object; confirm the object belongs "
                "to the reference identity before filing"
            )
        return (
            "different_data: the server answered with other content (its own object, an "
            "empty result or an error page with 200); read the differing fields"
        )
    return f"status {status} (reference got {base_status})"


def compare(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Compare every identity's response with the first (the reference identity)."""
    base = results[0]
    base_body: bytes = base.pop("_body")
    base_json = _json(base_body)
    rows = [base]
    for result in results[1:]:
        body: bytes = result.pop("_body")
        similarity = _similarity(base_body, body)
        result["similarity_to_reference"] = similarity
        result["hint"] = _hint(result.get("status"), base.get("status"), similarity)
        other = _json(body)
        if base_json is not None and other is not None:
            only_ref = sorted(set(base_json) - set(other))[:15]
            only_this = sorted(set(other) - set(base_json))[:15]
            changed = sorted(k for k in set(base_json) & set(other) if base_json[k] != other[k])
            result["json_diff"] = {
                "fields_only_in_reference": only_ref,
                "fields_only_here": only_this,
                "changed": changed[:20],
                "changed_count": len(changed),
                "id_like_fields_same": sorted(
                    k
                    for k in set(base_json) & set(other)
                    if k.rsplit(".", 1)[-1].lower() in _ID_FIELDS and base_json[k] == other[k]
                )[:10],
            }
        rows.append(result)
    return {"reference": base["identity"], "results": rows}


async def _send(client: Any, *, raw: bytes, connection: Any) -> dict[str, Any]:
    from caido_sdk_client.types import ReplaySendOptions  # noqa: PLC0415

    session = await client.replay.sessions.create()
    result = await asyncio.wait_for(
        client.replay.send(session.id, ReplaySendOptions(raw=raw, connection=connection)),
        timeout=30,
    )
    entry = getattr(result, "entry", None)
    request = getattr(entry, "request", None)
    response = getattr(entry, "response", None) or getattr(request, "response", None)
    return {
        "status": result.status,
        "error": result.error,
        "request_id": str(getattr(request, "id", "") or "") or None,
        "raw": getattr(response, "raw", None) if response is not None else None,
    }


def _outcome(name: str, sent: dict[str, Any]) -> dict[str, Any]:
    status, headers, body = _split_response(sent.get("raw"))
    row: dict[str, Any] = {
        "identity": name,
        "status": status,
        "length": len(body),
        "sha256": hashlib.sha256(body).hexdigest()[:12],
        "content_type": headers.get("content-type", ""),
        "request_id": sent.get("request_id"),
        "_body": body,
    }
    if headers.get("location"):
        row["location"] = headers["location"][:300]
    if sent.get("error"):
        row["error"] = str(sent["error"])[:300]
    return row


@function_tool(strict_mode=False, timeout=180)
async def diff_identity(
    ctx: RunContextWrapper,
    request_id: str,
    identities: list[Identity],
    url: str | None = None,
) -> str:
    """Replay a captured request as 2-4 identities and compare the responses (IDOR/BOLA test).

    Pick the request from list_requests (made as the object's owner). List the owner
    first (keep_captured_auth true if the capture already carries the owner's session),
    then the other identities: another user's headers/cookies, and one with no
    credentials at all for an anonymous check. The captured credentials are removed for
    every identity that does not keep them. You get status, length, body similarity to
    the first identity, the JSON fields that differ and a hint. A same_data hint is a
    lead, not proof: check the object really belongs to the first identity. Each replay
    has a request_id you can pass in traffic_refs when you file the finding.

    Args:
        request_id: The captured request (from list_requests).
        identities: 2-4 identities, reference (owner) first.
        url: Optional replacement URL (e.g. another object's id), same for every identity.
    """
    from strix.core.action_approvals import check_action  # noqa: PLC0415
    from strix.tools.proxy import caido_api  # noqa: PLC0415
    from strix.tools.proxy.tools import _call, _ctx_client  # noqa: PLC0415

    if not 2 <= len(identities) <= MAX_IDENTITIES:
        return json.dumps({"success": False, "error": "give 2 to 4 identities"})
    client = await _ctx_client(ctx)
    if client is None:
        return json.dumps({"success": False, "error": "proxy not available in this run"})
    try:
        captured = await _call(
            client,
            lambda c: caido_api.get_request_with_client(c, request_id, part="request"),
        )
    except Exception as exc:  # noqa: BLE001 - reported to the agent
        return json.dumps({"success": False, "error": f"cannot read {request_id}: {exc}"})
    if captured is None or captured.request.raw is None:
        return json.dumps({"success": False, "error": f"request {request_id} not found"})
    components = caido_api.parse_raw_request(captured.request.raw.decode("utf-8", "replace"))
    mods: dict[str, Any] = {"url": url} if url else {}
    full_url = caido_api.full_url_from_components(captured.request, components, mods)
    results: list[dict[str, Any]] = []
    for identity in identities:
        base = dict(components)
        if not identity.keep_captured_auth:
            base["headers"] = _strip_auth(dict(components["headers"]))
        patch: dict[str, Any] = {"headers": dict(identity.headers)}
        if identity.cookies:
            patch["cookies"] = dict(identity.cookies)
        modified = caido_api.apply_modifications(base, patch, full_url)
        connection, raw = caido_api.build_raw_request(
            method=modified["method"],
            url=modified["url"],
            headers=modified["headers"],
            body=modified["body"],
        )
        body = str(modified["body"] or "")
        blocked = await check_action(
            ctx,
            "repeat_request",
            {
                "method": str(modified["method"]).upper(),
                "url": modified["url"],
                "header_names": list(modified["headers"]),
                "body": body[:65536],
                "body_truncated": len(body) > 65536,
            },
        )
        if blocked is not None:
            return blocked
        try:
            sent = await _call(client, functools.partial(_send, raw=raw, connection=connection))
        except Exception as exc:  # noqa: BLE001 - one identity failing is part of the result
            sent = {"status": "ERROR", "error": str(exc), "raw": None, "request_id": None}
        results.append(_outcome(identity.name, sent))
    report = compare(results)
    report["success"] = True
    report["method"] = str(components.get("method") or "")
    report["url"] = full_url
    return json.dumps(report, ensure_ascii=False, default=str)


def identity_tools() -> tuple[Tool, ...]:
    return (diff_identity,)


__all__ = ["Identity", "compare", "diff_identity", "identity_tools"]
