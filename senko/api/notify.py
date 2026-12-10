"""Discord webhook notifications.

Senko posts to one Discord webhook:

- right away when a run reports a new finding at or above the chosen severity
  (Critical by default: company policy requires instant notice of Critical findings),
- when a run finishes (completed or stopped) and when it fails.

Messages carry the tenant, target, finding title, severity, CVSS and a link to the
Senko web UI. They never carry PoC payloads, requests/responses, endpoints, engine
logs, error text or credentials; titles go through the run's secret masking first.

The webhook URL is a secret (anyone with it can post to the channel): it is stored
server-side only and the browser gets ``webhook_set`` + a short hint.

Settings key ``notifications``; delivery status in ``notifications_status``.
Delivery runs on one background thread so the run poller never waits on Discord.
"""

from __future__ import annotations

import logging
import os
import queue
import re
import threading
import time
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import requests

from senko.api.auth import load_redactions, redact


if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from senko.api.db import Store


logger = logging.getLogger(__name__)

SETTINGS_KEY = "notifications"
STATUS_KEY = "notifications_status"
PUBLIC_URL_ENV = "SENKO_PUBLIC_URL"

DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "webhook_url": "",
    "min_severity": "critical",
    "on_run_finished": True,
    "on_run_failed": True,
    "mention": "",
    "public_url": "",
}

SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
MIN_SEVERITIES = ("critical", "high")
# Same palette as the web UI (charts.tsx).
COLORS = {
    "critical": 0xFF4D6D,
    "high": 0xFF8A3D,
    "medium": 0xF5C542,
    "low": 0x1FB6FF,
    "info": 0x64748B,
    "completed": 0x1FB6FF,
    "stopped": 0x64748B,
    "failed": 0xFF4D6D,
    "test": 0x7DF9FF,
}
ENDED = ("completed", "stopped", "failed")

WEBHOOK_PATTERN = re.compile(
    r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api(?:/v\d{1,2})?"
    r"/webhooks/(?P<id>\d{5,25})/(?P<token>[A-Za-z0-9_-]{20,200})"
    r"(?:\?thread_id=\d{5,25})?$"
)
MENTION_PATTERN = re.compile(r"^(?:@here|@everyone|<@&?\d{5,25}>)$")

MAX_EMBEDS = 10  # Discord's limit per message
MAX_TITLE = 200
TIMEOUT = 10
MAX_ATTEMPTS = 4
MAX_RETRY_WAIT = 30.0


class NotifyError(Exception):
    """A webhook could not be used or Discord refused the message."""


class SettingError(NotifyError):
    """A notification setting is not valid (HTTP 422)."""


# -- settings ----------------------------------------------------------------


def clean_webhook(url: str) -> str:
    url = url.strip()
    if not WEBHOOK_PATTERN.match(url):
        raise SettingError(
            "Paste a Discord webhook URL: https://discord.com/api/webhooks/<id>/<token> "
            "(Channel settings > Integrations > Webhooks > Copy Webhook URL)."
        )
    return url


def clean_mention(mention: str) -> str:
    mention = mention.strip()
    if mention and not MENTION_PATTERN.match(mention):
        raise SettingError("Mention must be @here, @everyone, <@&ROLE_ID> or <@USER_ID>.")
    return mention


def clean_public_url(url: str) -> str:
    url = url.strip().rstrip("/")
    if url and not re.match(r"^https?://[^\s/?#]+(?:/[^\s?#]*)?$", url):
        raise SettingError("Senko URL must look like http://host:8080 (no query or #).")
    return url


def webhook_hint(url: str) -> str:
    match = WEBHOOK_PATTERN.match(url or "")
    if not match:
        return ""
    return f"webhooks/{match['id']}/…{match['token'][-4:]}"


def public_config(config: dict[str, Any], status: dict[str, Any] | None) -> dict[str, Any]:
    """Settings as returned to the browser: never the webhook URL itself."""
    data = {**DEFAULTS, **config}
    url = data.pop("webhook_url") or ""
    data["webhook_set"] = bool(url)
    data["webhook_hint"] = webhook_hint(url)
    data["public_url_env"] = os.environ.get(PUBLIC_URL_ENV, "").strip()
    data["status"] = status or {}
    return data


# -- messages ----------------------------------------------------------------


def _rank(severity: Any) -> int:
    return SEVERITY_RANK.get(str(severity or "info").lower().strip(), 0)


def _key(finding: dict[str, Any]) -> str:
    return str(finding.get("id") or finding.get("title") or "")


def new_alerts(
    old: list[dict[str, Any]], new: list[dict[str, Any]], min_severity: str
) -> list[dict[str, Any]]:
    """Findings in ``new`` that reached ``min_severity`` since ``old``."""
    floor = SEVERITY_RANK.get(min_severity, SEVERITY_RANK["critical"])
    before = {_key(f): _rank(f.get("severity")) for f in old}
    out = []
    for finding in new:
        rank = _rank(finding.get("severity"))
        if rank >= floor and before.get(_key(finding), -1) < floor:
            out.append(finding)
    return out


def _clip(text: Any, limit: int) -> str:
    value = " ".join(str(text or "").split())
    return value if len(value) <= limit else value[: limit - 1] + "…"


def _plain(text: str) -> str:
    """Keep Discord from turning finding text into mentions, links or code blocks."""
    return text.replace("@", "@\u200b").replace("`", "'").replace("://", ":\u200b//")


def _link(public_url: str, target_id: str, tab: str) -> str:
    return f"{public_url}/#/target/{target_id}/{tab}" if public_url else ""


def _base_fields(tenant: dict[str, Any] | None, target: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "name": "Tenant",
            "value": _plain(_clip((tenant or {}).get("name") or "-", 200)),
            "inline": True,
        },
        {"name": "Target", "value": _plain(_clip(target.get("name") or "-", 200)), "inline": True},
    ]


def _link_field(link: str) -> list[dict[str, Any]]:
    if not link:
        return [
            {
                "name": "Open in Senko",
                "value": "Set the Senko URL in Settings > Notifications to get a link.",
                "inline": False,
            }
        ]
    return [{"name": "Open in Senko", "value": link, "inline": False}]


def _envelope(config: dict[str, Any], embeds: list[dict[str, Any]], text: str) -> dict[str, Any]:
    mention = config.get("mention") or ""
    allowed: dict[str, Any] = {"parse": []}
    if mention in ("@here", "@everyone"):
        allowed = {"parse": ["everyone"]}
    elif mention.startswith("<@&"):
        allowed = {"parse": [], "roles": [mention[3:-1]]}
    elif mention.startswith("<@"):
        allowed = {"parse": [], "users": [mention[2:-1]]}
    return {
        "username": "Senko",
        "content": f"{mention} {text}".strip() if mention else text,
        "allowed_mentions": allowed,
        "embeds": embeds,
    }


def finding_messages(
    config: dict[str, Any],
    tenant: dict[str, Any] | None,
    target: dict[str, Any],
    run: dict[str, Any],
    findings: list[dict[str, Any]],
    secrets: list[str],
) -> list[dict[str, Any]]:
    """One or more webhook bodies (10 embeds each) announcing new findings."""
    link = _link(config.get("public_url") or "", target["id"], "findings")
    embeds = []
    for finding in findings:
        severity = str(finding.get("severity") or "info").lower()
        title = _plain(
            _clip(redact(str(finding.get("title") or "Untitled finding"), secrets), MAX_TITLE)
        )
        fields = [
            *_base_fields(tenant, target),
            {"name": "Severity", "value": severity.upper(), "inline": True},
        ]
        cvss = finding.get("cvss")
        if isinstance(cvss, int | float) or (isinstance(cvss, str) and cvss.strip()):
            fields.append({"name": "CVSS", "value": _clip(cvss, 20), "inline": True})
        fields.append({"name": "Run", "value": run["id"], "inline": True})
        embeds.append(
            {
                "title": _clip(f"[{severity.upper()}] {title}", 256),
                "color": COLORS.get(severity, COLORS["info"]),
                "fields": fields + _link_field(link),
                "footer": {"text": "Senko · new finding"},
                "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
            }
        )
    top = max((_rank(f.get("severity")) for f in findings), default=0)
    label = "Critical" if top >= SEVERITY_RANK["critical"] else "High"
    what = f"New {label} finding" if len(findings) == 1 else f"{len(findings)} new findings"
    text = f"🚨 {what} on {_plain(_clip(target.get('name') or '-', 120))}"
    return [
        _envelope(config, embeds[i : i + MAX_EMBEDS], text)
        for i in range(0, len(embeds), MAX_EMBEDS)
    ]


def _duration(run: dict[str, Any]) -> str:
    try:
        start = datetime.fromisoformat(str(run.get("started_at") or run["created_at"]))
        end = datetime.fromisoformat(str(run["ended_at"]))
    except (KeyError, TypeError, ValueError):
        return ""
    seconds = max(0, int((end - start).total_seconds()))
    hours, rest = divmod(seconds, 3600)
    return f"{hours}h {rest // 60}m" if hours else f"{rest // 60}m {rest % 60}s"


def _counts(findings: list[dict[str, Any]]) -> str:
    counts: dict[str, int] = {}
    for finding in findings:
        sev = str(finding.get("severity") or "info").lower()
        counts[sev] = counts.get(sev, 0) + 1
    parts = [
        f"{counts[s]} {s}" for s in ("critical", "high", "medium", "low", "info") if s in counts
    ]
    return " · ".join(parts) or "none"


def run_message(
    config: dict[str, Any],
    tenant: dict[str, Any] | None,
    target: dict[str, Any],
    run: dict[str, Any],
) -> dict[str, Any]:
    """Webhook body for a run that ended. No error text: logs can hold secrets."""
    status = str(run.get("status"))
    heading = {"completed": "Run finished", "stopped": "Run stopped", "failed": "Run failed"}
    fields = [
        *_base_fields(tenant, target),
        {"name": "Status", "value": status, "inline": True},
        {"name": "Findings", "value": _counts(run.get("findings") or []), "inline": False},
    ]
    if duration := _duration(run):
        fields.append({"name": "Duration", "value": duration, "inline": True})
    cost = run.get("cost_usd")
    if isinstance(cost, int | float) and cost > 0:
        fields.append({"name": "LLM cost", "value": f"${cost:,.2f}", "inline": True})
    fields.append({"name": "Run", "value": run["id"], "inline": True})
    if status == "failed":
        fields.append({"name": "Why", "value": "See the run log in Senko.", "inline": False})
    embed = {
        "title": f"{heading.get(status, 'Run ended')}: {_plain(_clip(target.get('name'), 200))}",
        "color": COLORS.get(status, COLORS["stopped"]),
        "fields": fields + _link_field(_link(config.get("public_url") or "", target["id"], "runs")),
        "footer": {"text": "Senko · run"},
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    icon = {"completed": "✅", "stopped": "⏹️", "failed": "❌"}.get(status, "*")
    message = _envelope(config, [embed], f"{icon} {embed['title']}")
    if status != "failed":  # only failures and new findings ping people
        message["content"] = f"{icon} {embed['title']}"
        message["allowed_mentions"] = {"parse": []}
    return message


def test_message(config: dict[str, Any]) -> dict[str, Any]:
    link = config.get("public_url") or ""
    embed = {
        "title": "Senko test notification",
        "description": "Discord notifications are connected. New Critical findings and "
        "finished or failed runs will be posted to this channel.",
        "color": COLORS["test"],
        "fields": _link_field(f"{link}/#/notifications" if link else ""),
        "footer": {"text": "Senko · test"},
        "timestamp": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    return _envelope(config, [embed], "🔔 Senko test notification")


# -- delivery ----------------------------------------------------------------


def _retry_after(resp: requests.Response) -> float:
    try:
        body = resp.json()
        raw = body.get("retry_after") if isinstance(body, dict) else None
        value = float(raw) if isinstance(raw, int | float | str) else 0.0
    except (ValueError, TypeError):
        value = 0.0
    if not value:
        try:
            value = float(resp.headers.get("Retry-After") or 1)
        except ValueError:
            value = 1.0
    return min(max(value, 0.5), MAX_RETRY_WAIT)


def _refusal(resp: requests.Response) -> str:
    if resp.status_code in (401, 403, 404):
        return f"Discord refused the webhook (HTTP {resp.status_code}): it was deleted or is wrong."
    try:
        detail = resp.json().get("message")
    except (ValueError, AttributeError):
        detail = None
    return f"Discord answered HTTP {resp.status_code}" + (
        f": {_clip(detail, 200)}" if detail else ""
    )


def deliver(
    url: str,
    payload: dict[str, Any],
    *,
    post: Callable[..., requests.Response] = requests.post,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """POST one message; retries rate limits (429) and server/network errors."""
    last = "no attempt"
    for attempt in range(MAX_ATTEMPTS):
        try:
            resp = post(url, json=payload, timeout=TIMEOUT)
        except requests.RequestException as exc:
            last = f"Could not reach Discord: {exc.__class__.__name__}"
            sleep(2.0 * 2**attempt)
            continue
        if resp.status_code < 300:
            return
        if resp.status_code == 429:
            last = "Discord rate limit"
            sleep(_retry_after(resp))
            continue
        if resp.status_code >= 500:
            last = f"Discord answered HTTP {resp.status_code}"
            sleep(2.0 * 2**attempt)
            continue
        raise NotifyError(_refusal(resp))
    raise NotifyError(last)


class Notifier:
    """Builds alerts from run changes and posts them on a background thread."""

    def __init__(
        self,
        store: Store,
        data_dir: Path,
        *,
        post: Callable[..., requests.Response] = requests.post,
    ) -> None:
        self.store = store
        self.data = data_dir
        self.post = post
        self._queue: queue.Queue[tuple[str, dict[str, Any], str] | None] = queue.Queue()
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None

    # settings

    def config(self) -> dict[str, Any]:
        config = {**DEFAULTS, **(self.store.get_setting(SETTINGS_KEY) or {})}
        if not config["public_url"]:
            try:
                config["public_url"] = clean_public_url(os.environ.get(PUBLIC_URL_ENV, ""))
            except NotifyError:
                logger.warning("%s is not a valid URL; links are left out", PUBLIC_URL_ENV)
        return config

    def public(self) -> dict[str, Any]:
        stored = {**DEFAULTS, **(self.store.get_setting(SETTINGS_KEY) or {})}
        return public_config(stored, self.store.get_setting(STATUS_KEY))

    def save(self, update: dict[str, Any], *, webhook_url: str | None, clear: bool) -> None:
        with self._lock:
            stored = {**DEFAULTS, **(self.store.get_setting(SETTINGS_KEY) or {})}
            stored.update(update)
            if clear:
                stored["webhook_url"] = ""
            elif webhook_url:
                stored["webhook_url"] = clean_webhook(webhook_url)
            self.store.set_setting(SETTINGS_KEY, stored)

    def test(self, webhook_url: str | None, overrides: dict[str, Any]) -> None:
        config = {**self.config(), **overrides}
        url = clean_webhook(webhook_url) if webhook_url else config["webhook_url"]
        if not url:
            raise SettingError("Add a Discord webhook URL first.")
        try:
            deliver(url, test_message(config), post=self.post, sleep=lambda _s: None)
        except NotifyError as exc:
            self._status(str(exc))
            raise
        self._status("")

    def _status(self, error: str) -> None:
        """Record the last delivery: ``error`` empty means it went through."""
        status = dict(self.store.get_setting(STATUS_KEY) or {})
        if not error:
            status.update(last_ok_at=_now(), last_error="", last_error_at=None)
        else:
            status.update(last_error=error, last_error_at=_now())
        self.store.set_setting(STATUS_KEY, status)

    # events (called by the run poller; never raise)

    def run_changed(self, before: dict[str, Any], updates: dict[str, Any]) -> None:
        try:
            self._run_changed(before, updates)
        except Exception:
            logger.exception("notification for run %s failed", before.get("id"))

    def _run_changed(self, before: dict[str, Any], updates: dict[str, Any]) -> None:
        config = self.config()
        if not config["enabled"] or not config["webhook_url"]:
            return
        alerts = []
        if "findings" in updates:
            alerts = new_alerts(
                before.get("findings") or [], updates["findings"], config["min_severity"]
            )
        status = updates.get("status")
        ended = (
            status in ENDED
            and before.get("status") not in ENDED
            and (config["on_run_failed"] if status == "failed" else config["on_run_finished"])
        )
        if not alerts and not ended:
            return
        target = self.store.get_target(before["target_id"])
        if target is None:
            return
        tenant = self.store.get_tenant(target["tenant_id"])
        run = {**before, **updates}
        if alerts:
            secrets = load_redactions(self.data / "runs" / before["id"])
            for body in finding_messages(config, tenant, target, run, alerts, secrets):
                self._enqueue(config["webhook_url"], body, f"finding on {run['id']}")
        if ended:
            self._enqueue(
                config["webhook_url"],
                run_message(config, tenant, target, run),
                f"{status} {run['id']}",
            )

    def _enqueue(self, url: str, body: dict[str, Any], label: str) -> None:
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(
                    target=self._worker, name="senko-notify", daemon=True
                )
                self._thread.start()
        self._queue.put((url, body, label))

    def _worker(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                self._queue.task_done()
                return
            url, body, label = item
            try:
                deliver(url, body, post=self.post)
            except NotifyError as exc:
                logger.warning("Discord notification (%s) not delivered: %s", label, exc)
                self._status(str(exc))
            except Exception:
                logger.exception("Discord notification (%s) failed", label)
            else:
                self._status("")
            finally:
                self._queue.task_done()

    def flush(self, timeout: float = 10.0) -> None:
        """Wait until queued messages are sent (tests, shutdown)."""
        end = time.monotonic() + timeout
        while self._queue.unfinished_tasks and time.monotonic() < end:
            time.sleep(0.05)

    def close(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self._queue.put(None)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")
