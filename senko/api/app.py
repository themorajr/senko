"""Senko HTTP API (FastAPI).

Endpoints (all JSON, under ``/api``):

- ``GET/PUT  /settings/llm``              gateway URL, API key, provider, thinking level
- ``POST     /settings/llm/fetch-models`` load the model list from the gateway
- ``POST     /llm/ping``                  Test connection: one tiny request to the model
- ``POST     /targets/test``              Test connection: reach a target from the scan's
  network, with a picture of the page (no LLM)
- ``GET      /meta``                       guard templates, run levels, thinking levels
- ``POST     /instructions/parse``         split free text into Scope/Exclude/... and validate
- ``GET/POST /tenants``, ``GET/PUT/DELETE /tenants/{id}``, ``GET /tenants/{id}/dashboard``
- ``GET/POST /tenants/{id}/targets``, ``GET/DELETE /targets/{id}``, ``GET /targets/{id}/findings``
- ``GET      /targets/{id}/source-changes``  files a changed-files whitebox run would review
- ``GET/POST /targets/{id}/runs``, ``GET /runs``, ``GET /runs/{id}``, ``POST /runs/{id}/stop``
- ``GET      /runs/{id}/data/{kind}``      live run data (summary, transcript, findings, report)
- ``GET      /runs/{id}/findings/{fid}``   one finding in full
- ``GET      /runs/{id}/flow``             agent-flow graph + live agent list
- ``GET      /runs/{id}/agents/{aid}/events``  one agent's live transcript
- ``GET/POST /runs/{id}/steer``            operator instructions to running agents
- ``GET/POST /runs/{id}/chat``             Thunderline: two-way chat with the run's agents
- ``POST     /runs/{id}/requests/{rid}/answer``  answer an agent's operator-input request
- ``GET      /requests``                   open operator-input requests of every active run
- ``GET      /targets/{id}/live``          the run a target page should show live
- ``GET/POST /skills``, ``GET/DELETE /skills/{category}/{name}``, ``PUT .../enabled``
  engine skills (global: custom and switched-off skills apply to every run)
- ``GET/PUT  /notifications``, ``POST /notifications/test``  Discord webhook alerts
  (the webhook URL is write-only)
- ``GET /auth/status``, ``POST /auth/login|logout``, ``PUT/DELETE /auth/password``  admin
  password (STEP 8); every other route except ``/health`` and ``/worker/*`` needs it once set
- ``PUT /targets/{id}/findings/{key}/status``, ``GET /targets/{id}/findings.csv``,
  ``GET /tenants/{id}/findings.csv``  finding status and CSV export (STEP 8)
- ``GET /runs/{id}/traffic``, ``GET /runs/{id}/traffic/{rid}``  the HTTP requests of a run
- ``GET /targets/{id}/report.{md|html}``, ``GET /tenants/{id}/report.{md|html}``  reports (STEP 9)
- ``GET/PUT  /settings/web-search``        the agents' web_search provider (key write-only)
- ``GET/POST /guard-templates``, ``PUT/DELETE /guard-templates/{id}``  saved guard templates

The browser app (SPA) is served from ``/`` when a built bundle is present.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import shutil
import threading
import time
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from senko.api import guards, terms, websearch
from senko.api.admin import COOKIE as SESSION_COOKIE
from senko.api.admin import AdminAuth, AdminError, needs_login
from senko.api.assets import build_assets
from senko.api.auth import (
    OTP_MODES,
    empty_auth,
    load_redactions,
    merge_auth,
    redact,
    save_redactions,
    secret_values,
)
from senko.api.board import ROLES, Board
from senko.api.board_flow import build_board_flow, split_agent_id
from senko.api.channel import pending_requests, queue_item, read_chat, read_requests
from senko.api.conntest import CheckError, ping_llm, probe_target, target_problem
from senko.api.coverage import compare_row, read_coverage
from senko.api.database import database_url
from senko.api.db import compact_findings, new_id, now, open_store
from senko.api.evidence import EvidenceStore
from senko.api.findings import (
    STATUS_LABELS,
    STATUSES,
    annotate_runs,
    is_closed,
    register,
    to_csv,
)
from senko.api.flow import FlowCache, agent_events, read_steering, run_log
from senko.api.hostcheck import ALLOWED_ENV, HostPolicy
from senko.api.insights import ACTIVE, current_run, target_summary, tenant_dashboard, tenant_summary
from senko.api.instruction import parse_instruction, validate_target
from senko.api.levels import RUN_LEVELS, max_turns_for
from senko.api.llm import (
    DEFAULT_SETTINGS,
    PROVIDERS,
    THINKING_LEVELS,
    FetchError,
    api_style,
    failover_env,
    fetch_model_list,
    new_profile,
    public_settings,
    routing_slugs,
)
from senko.api.mission import (
    CHARTER_FILE,
    DECISION_SECONDS,
    EXTEND_OPTION,
    FINISH_OPTION,
    LEGACY_BLACKBOARD_ENV,
    NEW_RUN_MODES,
    VERIFY_NOTE,
    Missions,
    PlannedTask,
    apply_worker_write,
    internal_url,
    main_guidance,
    transcript_text,
    verify_finding_of,
)
from senko.api.names import ROLE_LABELS, display_name, rename_agents
from senko.api.notify import (
    MIN_SEVERITIES,
    Notifier,
    NotifyError,
    SettingError,
    clean_mention,
    clean_public_url,
)
from senko.api.outcome import run_outcome
from senko.api.pool import (
    LEAVE_OPTION,
    LOOP_DECISION_SECONDS,
    POOL_MODE,
    REQUEUE_OPTION,
    Pool,
    is_pool_task,
    queue_brief,
)
from senko.api.report import TargetReport, file_name, target_markdown, tenant_markdown, to_html
from senko.api.runs import LocalLauncher, build_run_spec, engine_targets, find_run_dir, log_tail
from senko.api.skills import (
    NAME_PATTERN as SKILL_NAME_PATTERN,
)
from senko.api.skills import (
    SETTINGS_KEY as SKILLS_KEY,
)
from senko.api.skills import (
    SkillError,
    delete_custom,
    find_skill,
    list_skills,
    read_skill,
    save_custom,
    validate_custom,
)
from senko.api.skills import engine_env as skills_env
from senko.api.source_changes import (
    CHANGED,
    CHANGES_FILE,
    FULL,
    MANIFEST_FILE,
    SANDBOX_PATH,
    Changes,
    change_record,
    compare,
    hash_files,
    manifest_text,
    read_manifest,
    read_record,
    scope_section,
)
from senko.api.sources import (
    ROOT_ENV,
    SourceError,
    browse,
    check_source,
    clean_rel,
    save_files,
    save_zip,
    sources_root,
    upload_limits,
    zip_folder,
)
from senko.api.toolbox import LIST_LIMIT as TOOL_LIST_LIMIT
from senko.api.toolbox import MAX_SOURCE as MAX_TOOL_SOURCE
from senko.api.toolbox import MAX_TOOLS, ToolError, ToolLibrary, agent_line, agent_view
from senko.api.traffic import get_request as traffic_request
from senko.api.traffic import list_traffic
from senko.api.verify import (
    BRIEF_DIR,
    BRIEF_DIR_ENV,
    BRIEF_FILE,
    NOTE_ENV,
    NOTE_FILE,
    QUEUE_REASON,
    RETEST_OUTCOMES,
    RETEST_PREFIX,
    VERIFIABLE,
    VERIFY_MODE,
    VERIFY_TURNS,
    build_brief,
    nexus_order,
    retest_brief,
    retest_key,
)
from senko.api.window import describe as describe_window
from senko.api.window import in_window, normalize_window
from senko.api.wstg import run_wstg
from strix.core.operator_inbox import MAX_ANSWER_CHARS, MAX_MESSAGE_CHARS
from strix.core.paths import runtime_state_dir
from strix.core.safe_json import dumps_bytes
from strix.core.scope_guard import TEMPLATES
from strix.interface.viewer.transcript import (
    build_run_state,
    read_report_markdown,
    read_run_summary,
    read_vulnerabilities,
)
from strix.tools.blackboard.client import TASK_FILE_ENV, TOKEN_ENV, URL_ENV
from strix.tools.blackboard.mission import PLANNER_NAME, VERIFIER_NAME, role_for_name
from strix.tools.blackboard.scan_import import MAX_BYTES as SCAN_MAX_BYTES
from strix.tools.blackboard.scan_import import parse_scan
from strix.tools.blackboard.sentinel import RETEST_ENV, VERIFY_ENV


if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from senko.api.runs import Launcher, RunSpec


logger = logging.getLogger(__name__)

LLM_KEY = "llm"
PROFILES_KEY = "llm_profiles"
_ACTIVE = ACTIVE


class LlmSettingsIn(BaseModel):
    gateway_url: str = ""
    api_key: str | None = Field(default=None, description="Omit to keep the stored key")
    provider: Literal["openai", "openrouter", "anthropic"] = "openai"
    thinking_level: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"] = "high"
    default_model: str = ""
    provider_routing: str = Field(default="", max_length=500)
    small_model: bool = False


class LlmProfileIn(LlmSettingsIn):
    name: str = Field(min_length=1, max_length=80)


class FetchModelsIn(BaseModel):
    gateway_url: str | None = None
    api_key: str | None = None
    provider: Literal["openai", "openrouter", "anthropic"] | None = None


class LlmPingIn(LlmSettingsIn):
    """The profile form as it is now: nothing is saved."""

    profile_id: str | None = Field(default=None, description="Whose stored key to use")


class TargetTestIn(BaseModel):
    target: str = Field(min_length=1, max_length=2000)
    exclude: list[str] = Field(default=[], max_length=1000)


class InstructionIn(BaseModel):
    text: str


class TenantIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    contact: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=4000)


class SteerIn(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    agent_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


class ChatIn(SteerIn):
    pass


class AnswerIn(BaseModel):
    value: str = Field(min_length=1, max_length=MAX_ANSWER_CHARS)


class AuthIn(BaseModel):
    """Target Authentication. Secrets: ``None`` keeps the stored value."""

    login_url: str = Field(default="", max_length=2000)
    instructions: str = Field(default="", max_length=8000)
    username: str = Field(default="", max_length=500)
    otp_mode: Literal["none", "totp", "operator"] = "none"
    password: str | None = Field(default=None, max_length=1000)
    cookies: str | None = Field(default=None, max_length=16000)
    headers: str | None = Field(default=None, max_length=16000)
    totp_secret: str | None = Field(default=None, max_length=200)


def with_mission_roles(payload: dict[str, Any]) -> dict[str, Any]:
    """Mission runs: the root agent is Main, "Planner..." agents plan, the rest work.

    Names are shown as their display names (STEP 7E): Nexus, Cortex, Sentinel.
    """
    agents = [dict(a) for a in payload.get("agents") or [] if isinstance(a, dict)]
    roles: dict[str, str] = {}
    names: dict[str, str] = {}
    for agent in agents:
        role = "main" if not agent.get("parent_id") else role_for_name(str(agent.get("name") or ""))
        roles[agent["id"]] = agent["role"] = role
        names[agent["id"]] = agent["name"] = display_name(str(agent.get("name") or ""), role)
    nodes = []
    for raw in payload.get("nodes") or []:
        item = dict(raw)
        agent_id = str(item.get("agent_id") or "")
        node_role = roles.get(agent_id)
        if node_role:
            item["role"] = node_role
            if item.get("agent_name"):
                item["agent_name"] = names[agent_id]
            if item.get("type") in ("goal", "intent") and item.get("label") in (
                PLANNER_NAME,
                VERIFIER_NAME,
            ):
                item["label"] = names[agent_id]
        nodes.append(item)
    return {**payload, "agents": agents, "nodes": nodes}


NEXUS = ROLE_LABELS["main"]  # Main's display name (STEP 7E)

# STEP 7C-1: pause/resume, test windows, mission budget checkpoints and extension.
# Budget: 25/50/75% are only logged on the Grid (agents are not told, so they do not
# wind down early); at 90% the run pauses and the operator picks how much to add.
BUDGET_STEPS = (25, 50, 75)
BUDGET_ASK_AT = 90
BUDGET_ASK_MODES = ("strix", "mission")
# Runs that review a whitebox target's whole source, or only its changed files.
SOURCE_REVIEW_MODES = ("strix", "mission")
NO_CHANGES = "no source file changed since the last completed run"
BUDGET_DECISION_SECONDS = 1800
BUDGET_MAX_ADD = 10_000.0
WRAP_OPTION = "Wrap up now with the remaining budget"
ADD_OPTION = "Continue: add ${amount}"
ADD_PATTERN = re.compile(r"^Continue: add \$(\d{1,5}(?:\.\d{1,2})?)$")
WRAP_NOTE = (
    "Senko: 90% of the LLM budget is used and the operator chose to wrap up. Start no "
    "new work: let running agents finish or stop them, file only what is confirmed, "
    "then end the scan with your final report."
)
EXTEND_MIN_TURNS = 50
DELETE_CHALLENGE_SECONDS = 300  # how long a delete check (name + sum) stays valid
PAUSE_NOTES = {
    "operator": "Paused by the operator; the session is kept for resume.",
    "window": "Paused: outside the target's test window. Resumes when it opens.",
    "budget": "Paused at 90% of the LLM budget: waiting for the operator to add budget.",
}


class TestWindowIn(BaseModel):
    start: str = Field(default="", max_length=5)
    end: str = Field(default="", max_length=5)
    tz: str = Field(default="UTC", max_length=64)


class TargetIn(BaseModel):
    name: str = Field(default="", max_length=120)
    scope: list[str]
    exclude: list[str] = []
    guard_template: str = "strict"
    run_level: str = "med"
    goal: str | None = None
    model: str = ""
    notes: str | None = None
    bulk: bool = False
    llm_profile_id: str | None = None
    budget_usd: float = Field(default=0, ge=0, le=100_000, allow_inf_nan=False)
    auth: AuthIn | None = None
    auth_clear: list[Literal["password", "cookies", "headers", "totp_secret"]] = []
    whitebox: bool = False
    source_dir: str = Field(default="", max_length=1000)
    source_read_only: bool = True
    # Workers the Planner may run at once in a mission run (STEP 7B-2).
    max_workers: int = Field(default=3, ge=1, le=8)
    # Test window (STEP 7C-1): {"start": "23:00", "end": "03:00", "tz": "Asia/Bangkok"}.
    test_window: TestWindowIn | None = None
    # Striker pool (v0.9.0d): who starts Strikers in a mission, and each Striker's caps.
    spawn_mode: Literal["pool", "cortex"] = "pool"
    striker_turns: int = Field(default=60, ge=10, le=300)
    striker_minutes: int = Field(default=20, ge=3, le=120)
    noise: Literal["quiet", "balanced", "aggressive"] = "balanced"
    # v0.9.0h: backup LLM profiles tried in order when the main one is out of credit or down.
    llm_fallbacks: list[str] = Field(default_factory=list, max_length=3)


class SkillIn(BaseModel):
    category: str = Field(default="custom", pattern=SKILL_NAME_PATTERN)
    name: str = Field(pattern=SKILL_NAME_PATTERN)
    description: str = Field(default="", max_length=500)
    content: str = Field(min_length=1, max_length=400_000)
    replace: bool = False


class SkillToggleIn(BaseModel):
    enabled: bool


class GuardTemplateIn(BaseModel):
    """A saved guard template: a guard mode + Exclude list + notes to reuse."""

    name: str = Field(max_length=80)
    description: str = Field(default="", max_length=300)
    mode: str = "strict"
    exclude: list[str] = Field(default_factory=list, max_length=500)
    notes: str = Field(default="", max_length=4000)
    noise: Literal["", "quiet", "balanced", "aggressive"] = ""


class WebSearchIn(BaseModel):
    """Web search for the agents. ``api_key``: ``None``/empty keeps the stored key."""

    provider: Literal["searxng", "auto", "openrouter", "exa", "perplexity", "off"] = "searxng"
    api_key: str | None = Field(default=None, max_length=300)
    api_key_clear: bool = False
    profile_id: str = Field(default="", max_length=64)
    model: str = Field(default="", max_length=200)
    max_results: int = Field(default=5, ge=1, le=20)
    searxng_url: str = Field(default="", max_length=300)


class NotificationsIn(BaseModel):
    """Discord settings. ``webhook_url``: ``None``/empty keeps the stored URL."""

    enabled: bool = True
    webhook_url: str | None = Field(default=None, max_length=500)
    webhook_clear: bool = False
    min_severity: Literal["critical", "high"] = "critical"
    on_run_finished: bool = True
    on_run_failed: bool = True
    mention: str = Field(default="", max_length=40)
    public_url: str = Field(default="", max_length=300)


class NotifyTestIn(BaseModel):
    webhook_url: str | None = Field(default=None, max_length=500)
    mention: str | None = Field(default=None, max_length=40)
    public_url: str | None = Field(default=None, max_length=300)


class RunStartIn(BaseModel):
    budget_usd: float | None = Field(default=None, ge=0, le=100_000, allow_inf_nan=False)
    # "strix": the classic engine run (one root agent spawning sub-agents);
    # "blackboard": tasks on a shared board, one Strix worker per task (STEP 7A);
    # "mission": one Strix session, Main -> one Planner -> a few workers (STEP 7B-2).
    mode: Literal["mission", "strix", "blackboard"] = "strix"
    # Whitebox: "changed" = only the files that changed since the last completed run.
    source_scope: Literal["full", "changed"] = "full"


class AupIn(BaseModel):
    version: str = Field(max_length=40)
    agree: bool = False


class LoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class PasswordIn(BaseModel):
    current: str = Field(default="", max_length=200)
    new: str = Field(default="", max_length=200)
    # First password only (no password yet): the token the server printed to its log.
    setup_token: str = Field(default="", max_length=200)


class EvidenceAttachIn(BaseModel):
    fkey: str = Field(min_length=1, max_length=64)
    role: Literal["baseline", "proof", "verification", "supporting"] = "proof"
    note: str = Field(default="", max_length=500)


class FindingStatusIn(BaseModel):
    status: Literal["open", "retest", "fixed", "accepted_risk", "false_positive"]
    note: str = Field(default="", max_length=2000)


class BoardTaskIn(BaseModel):
    """A task the operator puts on a blackboard run's board."""

    title: str = Field(min_length=1, max_length=200)
    objective: str = Field(min_length=1, max_length=4000)
    role: Literal["recon", "mapping", "vuln", "exploit", "verify", "general"] = "general"
    prerequisites: list[str] = Field(default=[], max_length=20)
    priority: int = Field(default=60, ge=0, le=100)


class WorkerFactsIn(BaseModel):
    facts: list[dict[str, Any]] = Field(max_length=40)


class WorkerLeadIn(BaseModel):
    title: str = Field(max_length=300)
    endpoint: str | None = Field(default=None, max_length=1000)
    parameter: str | None = Field(default=None, max_length=200)
    method: str | None = Field(default=None, max_length=10)
    vuln_class: str | None = Field(default=None, max_length=60)
    severity: str | None = Field(default=None, max_length=20)
    summary: str | None = Field(default=None, max_length=8000)


class WorkerRetestIn(BaseModel):
    """A retest Sentinel's result (v0.9.0h)."""

    outcome: Literal["still_present", "fixed", "inconclusive"]
    evidence: str = Field(max_length=8000)
    summary: str = Field(default="", max_length=2000)
    variants_tried: list[str] = Field(default_factory=list, max_length=20)


class WorkerVerifyIn(BaseModel):
    # Mission Sentinels name the filed report; an on-demand Sentinel's task names its finding.
    report_id: str = Field(default="", max_length=100)
    finding_id: str = Field(default="", max_length=64)  # a Grid finding (v0.9.0c)
    verdict: Literal["verified", "false_positive", "inconclusive", "unverified"]
    evidence: str = Field(max_length=8000)
    summary: str = Field(default="", max_length=2000)


class RunDeleteIn(BaseModel):
    """Deleting a run is permanent: the operator types its name and solves a sum."""

    confirm_name: str = Field(max_length=200)
    challenge: str = Field(max_length=100)
    answer: str = Field(max_length=20)


class VerifyIn(BaseModel):
    """Send a Sentinel to verify one Grid finding (v0.9.0a); budget 0 = unlimited."""

    budget_usd: float | None = Field(default=None, ge=0, le=100_000, allow_inf_nan=False)


class WorkerToolIn(BaseModel):
    name: str = Field(max_length=60)
    description: str = Field(max_length=2000)
    language: str = Field(max_length=20)
    source: str = Field(max_length=MAX_TOOL_SOURCE * 2)
    usage: str = Field(default="", max_length=4000)
    tags: list[str] = Field(default=[], max_length=20)
    based_on: str = Field(default="", max_length=60)
    agent: str = Field(default="", max_length=120)


class WorkerToolUseIn(BaseModel):
    ok: bool
    agent: str = Field(default="", max_length=120)


class ToolEnabledIn(BaseModel):
    enabled: bool


class PoolQueueIn(BaseModel):
    """Cortex queues tasks (Striker pool, v0.9.0d); the pool keeps at most 4 per call."""

    tasks: list[dict[str, Any]] = Field(max_length=8)


class HypothesesIn(BaseModel):
    """Cortex records hypotheses on the Grid (v0.9.0g)."""

    items: list[dict[str, Any]] = Field(max_length=10)


class HypothesisCloseIn(BaseModel):
    status: Literal["confirmed", "refuted", "abandoned"]
    reason: str = Field(min_length=1, max_length=2000)


class PoolHeartbeatIn(BaseModel):
    items: list[dict[str, Any]] = Field(default=[], max_length=50)


class PoolRelayIn(BaseModel):
    status: Literal["done", "partial", "blocked"]
    summary: str = Field(max_length=8000)
    tried: list[str] = Field(default=[], max_length=60)
    next_steps: list[str] = Field(default=[], max_length=60)
    blocker: str = Field(default="", max_length=4000)
    source: Literal["worker", "auto"] = "auto"
    turns: int = Field(default=0, ge=0, le=100_000)
    loop: bool = False
    agent_id: str = Field(default="", max_length=40)


class PoolReleaseIn(BaseModel):
    reason: str = Field(default="", max_length=1000)
    provider_error: bool = False


class PoolCancelIn(BaseModel):
    task_ids: list[str] = Field(max_length=20)
    reason: str = Field(default="", max_length=300)


class QueueTaskIn(BaseModel):
    """A task the operator adds to a mission run's Striker queue."""

    title: str = Field(min_length=1, max_length=200)
    objective: str = Field(min_length=1, max_length=4000)
    role: Literal["recon", "mapping", "vuln", "exploit", "general"] = "general"
    priority: int = Field(default=90, ge=0, le=100)
    prerequisites: list[str] = Field(default=[], max_length=8)
    mutating: bool = False
    host: str = Field(default="", max_length=200)


class QueuePriorityIn(BaseModel):
    priority: int = Field(ge=0, le=100)


class WorkerHandoffIn(BaseModel):
    status: Literal["done", "partial", "blocked"]
    summary: str = Field(max_length=8000)
    tried: list[str] = Field(default=[], max_length=60)
    next_steps: list[str] = Field(default=[], max_length=60)
    blocker: str | None = Field(default=None, max_length=4000)


class CleanJSONResponse(JSONResponse):
    """JSON for text a model or a target wrote: a broken character must not fail the page."""

    def render(self, content: Any) -> bytes:
        return dumps_bytes(content)


def run_cost(summary: dict[str, Any]) -> float | None:
    """The engine's spend so far (USD) from run.json's ``llm_usage``."""
    usage = summary.get("llm_usage")
    cost = usage.get("cost") if isinstance(usage, dict) else None
    return round(float(cost), 6) if isinstance(cost, int | float) else None


def create_app(  # noqa: PLR0915 - one closure per route keeps state local
    data_dir: Path | str = "senko-data",
    *,
    launcher: Launcher | None = None,
    static_dir: Path | None = None,
    poll_seconds: float = 2.0,
    steer_wait_seconds: float = 4.0,
    sources_dir: Path | str | None = None,
) -> FastAPI:
    data = Path(data_dir).resolve()
    if sources_dir is not None:
        src_root = Path(sources_dir).resolve()
    elif os.environ.get(ROOT_ENV, "").strip():
        src_root = sources_root()
    else:  # `senko serve` without SENKO_SOURCES_DIR: keep uploads with the data
        src_root = data / "sources"
    with suppress(OSError):
        src_root.mkdir(parents=True, exist_ok=True)
    store = open_store(data, database_url())
    board = Board(store)
    pool = Pool(board)
    evidence = EvidenceStore(store, board, data)
    tools = ToolLibrary(store)
    runner: Launcher = launcher or LocalLauncher()
    stop_event = threading.Event()
    flows = FlowCache()
    notifier = Notifier(store, data)

    profiles_lock = threading.RLock()

    def load_profiles() -> dict[str, Any]:
        """Saved LLM profiles. The pre-v0.6 single setting becomes profile "Default"."""
        with profiles_lock:
            stored = store.get_setting(PROFILES_KEY)
            if not stored or not stored.get("profiles"):
                legacy = {**DEFAULT_SETTINGS, **(store.get_setting(LLM_KEY) or {})}
                first = new_profile(new_id("llm"), "Default", legacy)
                stored = {"default_id": first["id"], "profiles": [first]}
                store.set_setting(PROFILES_KEY, stored)
            return dict(stored)

    def get_profile(profile_id: str | None) -> dict[str, Any] | None:
        """A profile by id; ``None`` means the default profile."""
        stored = load_profiles()
        wanted = profile_id or stored["default_id"]
        found = next((p for p in stored["profiles"] if p["id"] == wanted), None)
        return {**DEFAULT_SETTINGS, **found} if found else None

    def save_profile(profile: dict[str, Any]) -> dict[str, Any]:
        with profiles_lock:
            stored = load_profiles()
            items = [p for p in stored["profiles"] if p["id"] != profile["id"]]
            index = next(
                (i for i, p in enumerate(stored["profiles"]) if p["id"] == profile["id"]),
                len(items),
            )
            items.insert(index, profile)
            store.set_setting(PROFILES_KEY, {**stored, "profiles": items})
        return profile

    def llm_settings() -> dict[str, Any]:
        profile = get_profile(None)
        assert profile is not None
        return profile

    def profile_or_404(profile_id: str) -> dict[str, Any]:
        profile = get_profile(profile_id)
        if profile is None:
            raise HTTPException(status_code=404, detail="LLM profile not found")
        return profile

    def _same_gateway(a: str | None, b: str | None) -> bool:
        return (a or "").strip().rstrip("/").lower() == (b or "").strip().rstrip("/").lower()

    def _key_for(current: dict[str, Any], gateway_url: str | None, api_key: str | None) -> str:
        """The API key to use with ``gateway_url``: the stored key only for its own gateway.

        A stored key is never sent to a different gateway: whoever changes the URL
        must type the key again, or the key could be pointed at a server that
        records it (the key is write-only everywhere else).
        """
        if api_key is not None:
            return api_key
        stored = str(current.get("api_key") or "")
        if (
            stored
            and gateway_url is not None
            and not _same_gateway(gateway_url, current.get("gateway_url"))
        ):
            raise HTTPException(
                status_code=422,
                detail=[
                    {
                        "field": "api_key",
                        "message": "Enter the API key again: the gateway URL changed.",
                    }
                ],
            )
        return stored

    def update_profile(current: dict[str, Any], body: LlmSettingsIn) -> dict[str, Any]:
        update = body.model_dump()
        update["api_key"] = _key_for(current, body.gateway_url, body.api_key)
        update["provider_routing"] = ", ".join(routing_slugs(body.provider_routing))
        if update["gateway_url"] != current.get("gateway_url"):
            update["models"] = []
            update["model_limits"] = {}
            update["fetched_at"] = None
        return save_profile({**current, **update})

    def fetch_into(current: dict[str, Any], body: FetchModelsIn) -> dict[str, Any]:
        gateway = body.gateway_url or current["gateway_url"]
        key = _key_for(current, gateway, body.api_key)
        provider = body.provider or current["provider"]
        try:
            models, limits = fetch_model_list(gateway, key, provider)
        except FetchError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        merged = {
            **current,
            "gateway_url": gateway,
            "api_key": key,
            "provider": provider,
            "models": models,
            "model_limits": limits,
            "fetched_at": now(),
        }
        if merged["default_model"] not in models:
            merged["default_model"] = models[0]
        return save_profile(merged)

    def mission_context(run: dict[str, Any]) -> dict[str, Any] | None:
        """What a blackboard run's next worker is started with, read fresh each time."""
        target = store.get_target(run["target_id"])
        if target is None:
            return None
        try:
            source = whitebox_source(target)
        except HTTPException:
            return None
        return {
            "target": target,
            "llm": get_profile(target.get("llm_profile_id")) or llm_settings(),
            "tenant": store.get_tenant(target["tenant_id"]),
            "auth": store.get_target_auth(target["id"]),
            "source": source,
        }

    missions = Missions(
        store,
        data,
        runner,
        context=mission_context,
        spec_extras=lambda spec: spec.env.update(
            {
                **skills_env(data, disabled_skills()),
                **search_env(str(spec.env.get("STRIX_LLM") or "").startswith("openrouter/")),
            }
        ),
    )

    def sync_runs() -> None:  # noqa: PLR0912, PLR0915
        for run in store.list_runs():
            if run["mode"] == VERIFY_MODE and run["status"] == "queued" and not run["handle"]:
                try:
                    _start_queued_verify(run)
                except Exception:
                    logger.exception("verify run %s could not start", run["id"])
                continue
            if run["status"] == "paused":
                try:
                    _paused_tick(run)
                except Exception:
                    logger.exception("paused run %s could not continue", run["id"])
                continue
            if run["status"] not in _ACTIVE or not run["handle"]:
                continue
            if run["mode"] == "blackboard":
                board_updates = missions.tick(run)
                store.update_run(run["id"], **board_updates)
                notifier.run_changed(run, board_updates)
                continue
            workdir = data / "runs" / run["id"]
            updates: dict[str, Any] = {}
            run_dir = find_run_dir(workdir)
            if run_dir is not None:
                if run["run_name"] != run_dir.name:
                    updates["run_name"] = run_dir.name
                findings = compact_findings(read_vulnerabilities(run_dir))
                # A verify run's reports join its parent run's findings (_verify_sync).
                if findings != run["findings"] and run["mode"] != VERIFY_MODE:
                    updates["findings"] = findings
            code = runner.poll(run["handle"])
            summary = read_run_summary(run_dir) if run_dir else {}
            cost = run_cost(summary)
            if cost is not None and cost != run.get("cost_usd"):
                updates["cost_usd"] = cost
            if run["mode"] in BUDGET_ASK_MODES and cost is not None and code is None:
                _budget_checkpoint(run, cost, run_dir)
            if code is None and run["status"] == "running":
                target = store.get_target(run["target_id"]) or {}
                if not in_window(target.get("test_window")):
                    _pause(run, "window")
            status = None
            if code is not None and run["status"] == "pausing":
                # The engine stopped for a pause: keep the session, no end time.
                updates.update(status="paused", exit_code=code)
            elif code is not None:
                engine_status = str(summary.get("status") or "")
                if run["status"] == "stopping":
                    status = "stopped"
                elif engine_status in ("completed", "stopped", "failed"):
                    status = engine_status
                else:
                    status = "completed" if code in (0, 2) else "failed"
                updates.update(status=status, exit_code=code, ended_at=now())
                if status == "failed":
                    updates["error"] = log_tail(workdir)
                elif status == "stopped" and _budget_wrapped(run["id"]):
                    # The operator chose to wrap up at 90%; the limit ended it.
                    status = "completed"
                    updates["status"] = status
                elif run["mode"] == "mission" and status == "stopped" and run_dir is not None:
                    # Out of turns or budget: Main asks whether to extend (popup).
                    _ask_extend(run)
                    status = None
                    updates.update(status="paused", pause_reason="extend")
                    updates.pop("ended_at")
            elif run["status"] == "queued":
                updates["status"] = "running"
            if run["mode"] == "mission":
                # Filed reports join the board (search, dedup); close the session task.
                try:
                    filed = _unchecked(run, missions.sync_session(run, run_dir, status))
                    if filed and code is None and run_dir is not None:
                        _send_verifier(run_dir, filed)
                    if status is not None:
                        _close_in_run_sentinels(run, status)
                    if run.get("spawn_mode") == POOL_MODE:
                        _pool_sync(run, status)
                    marks = missions.verification(run["id"])
                    findings = [
                        {**f, "verification": marks.get(str(f.get("id")), "reported")}
                        for f in updates.get("findings", run["findings"])
                    ]
                    if findings != run["findings"]:
                        updates["findings"] = findings
                except Exception:
                    logger.exception("mission board sync failed for %s", run["id"])
            if run["mode"] == VERIFY_MODE:
                try:
                    _verify_sync(run, run_dir, status)
                except Exception:
                    logger.exception("verify run sync failed for %s", run["id"])
            store.update_run(run["id"], **updates)
            notifier.run_changed(run, updates)
            try:
                evidence.ingest(store.get_run(run["id"]) or run, run_dir)
            except Exception:
                logger.exception("evidence sync failed for %s", run["id"])

    def _unchecked(run: dict[str, Any], filed: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Filed reports that still need a Verifier: not one a Sentinel filed itself."""
        if not filed:
            return filed
        checked = {
            ref.rpartition(":")[2]
            for f in board.findings(run["id"])
            if f.get("verify_run_id") == run["id"] or f.get("verdict")
            for ref in str(f.get("report_ref") or "").split()
        }
        return [v for v in filed if str(v.get("id")) not in checked]

    def _close_in_run_sentinels(run: dict[str, Any], status: str) -> None:
        """The run ended: Grid findings still waiting for its Sentinel become unverified."""
        for finding in board.findings(run["id"]):
            if finding.get("verify_run_id") == run["id"] and not finding.get("verdict"):
                why = "the run was stopped" if status == "stopped" else f"the run {status}"
                board.set_verdict(
                    finding["id"],
                    "unverified",
                    note=f"No verdict: {why} before the Sentinel ended.",
                )
                board.add_event(
                    run["id"],
                    actor="verifier",
                    kind="verify",
                    summary=f"{finding['title']}: unverified ({why})",
                    detail={"finding_id": finding["id"], "on_demand": True},
                )

    def _send_verifier(run_dir: Path, filed: list[dict[str, Any]]) -> None:
        """Tell Main about newly filed findings so it sends a Verifier (STEP 7C-2)."""
        lines = [
            f"- report id {v.get('id')}: {v.get('title')} ({v.get('severity')}) at "
            f"{v.get('endpoint') or v.get('target') or '?'}"
            for v in filed[:10]
        ]
        note = (
            f"New finding(s) filed by the team. Send a {ROLE_LABELS['verifier']} (create_agent, "
            'name "Verifier ...", one at a time) for each to reproduce it with a Safe PoC:\n'
            + "\n".join(lines)
        )
        with contextlib.suppress(Exception):
            queue_item(
                run_dir,
                {"kind": "steer", "agent_id": None, "message": note},
                prefix="st",
                wait_seconds=0,
            )

    def _extend_turns(run: dict[str, Any]) -> int:
        return max(int(run["max_turns"] or 0) // 2, EXTEND_MIN_TURNS)

    def _ask_extend(run: dict[str, Any]) -> None:
        turns = _extend_turns(run)
        budget = float(run.get("budget_usd") or 0)
        spent = float(run.get("cost_usd") or 0)
        limit = f"{run['max_turns']} turns per agent"
        if budget > 0:
            limit += f", ${spent:.2f} of ${budget:.2f} spent"
        question = (
            f"The mission stopped at its limit ({limit}) before {NEXUS} finished. "
            "Extend and continue from where it stopped, or finish now?"
        )
        option = EXTEND_OPTION.format(turns=turns)
        board.add_decision(
            run["id"],
            kind="extend",
            question=question,
            options=[option, FINISH_OPTION],
            default_option=FINISH_OPTION,
            timeout_seconds=DECISION_SECONDS,
            detail={"turns": turns},
        )
        board.add_event(run["id"], actor="main", kind="extend", summary=question)

    def _paused_tick(run: dict[str, Any]) -> None:  # noqa: PLR0912
        """A paused run: resume it when its window opens or the operator extends it."""
        reason = run.get("pause_reason") or ""
        if reason == "window":
            target = store.get_target(run["target_id"])
            if target is None:
                _finish_paused(run, "stopped")
            elif in_window(target.get("test_window")):
                _launch(run, target)
            return
        if reason == "budget":
            _budget_answer(run)
            return
        if reason != "extend":
            return
        for decision in board.expired_decisions(run["id"]):
            board.answer_decision(decision["id"], decision["default_option"], by="timeout")
        for decision in board.unhandled_decisions(run["id"]):
            if decision["kind"] != "extend":
                continue
            board.mark_handled(decision["id"])
            if str(decision.get("answer") or "").startswith("Extend"):
                turns = int(decision["detail"].get("turns") or _extend_turns(run))
                fields: dict[str, Any] = {"max_turns": int(run["max_turns"]) + turns}
                budget = float(run.get("budget_usd") or 0)
                if budget > 0:
                    fields["budget_usd"] = round(budget * 1.5, 2)
                store.update_run(run["id"], **fields)
                board.add_event(
                    run["id"],
                    actor="main",
                    kind="extend",
                    summary=f"Extended by {turns} turns; continuing.",
                )
                target = store.get_target(run["target_id"])
                if target is None:
                    _finish_paused(run, "stopped")
                else:
                    _launch({**run, **fields}, target)
            else:
                by = "the operator" if decision["answered_by"] == "operator" else "timeout"
                board.add_event(run["id"], actor="main", kind="finish", summary=f"Finished ({by}).")
                _finish_paused(run, "completed")
            return

    def _budget_checkpoint(run: dict[str, Any], cost: float, run_dir: Path | None) -> None:
        """Classic + mission runs: log 25/50/75% (mission Grid), ask at 90% (popup)."""
        budget = float(run.get("budget_usd") or 0)
        if budget <= 0 or run_dir is None or run["status"] != "running":
            return
        if cost >= budget * BUDGET_ASK_AT / 100:
            _ask_budget(run, cost, budget)
            return
        if run["mode"] != "mission":
            return
        crossed = [step for step in BUDGET_STEPS if cost >= budget * step / 100]
        if not crossed:
            return
        done = {
            int(e["detail"].get("step") or 0)
            for e in board.events(run["id"], actor="main")
            if e["kind"] == "budget"
        }
        step = crossed[-1]
        if step in done or (done and max(done) >= step):
            return
        # Logged only: telling the agents makes them wind down long before the limit.
        note = f"Budget checkpoint: {step}% of the ${budget:.2f} LLM budget is used (${cost:.2f})."
        board.add_event(run["id"], actor="main", kind="budget", summary=note, detail={"step": step})

    def _budget_decisions(run_id: str) -> list[dict[str, Any]]:
        return [d for d in board.decisions(run_id) if d["kind"] == "budget"]

    def _budget_wrapped(run_id: str) -> bool:
        return any(
            d["status"] in ("answered", "timeout") and d.get("answer") == WRAP_OPTION
            for d in _budget_decisions(run_id)
        )

    def _add_options(budget: float) -> list[str]:
        amounts = sorted({max(round(budget * share, 2), 0.1) for share in (0.5, 1.0, 2.0)})
        return [ADD_OPTION.format(amount=f"{a:.2f}") for a in amounts]

    def _ask_budget(run: dict[str, Any], cost: float, budget: float) -> None:
        """90% spent: pause the run and ask whether (and how much) to add."""
        if any(
            abs(float(d["detail"].get("budget") or 0) - budget) < 0.005
            for d in _budget_decisions(run["id"])
        ):
            return  # already asked at this budget (e.g. the operator chose to wrap up)
        question = (
            f"This run has used {BUDGET_ASK_AT}% of its LLM budget (${cost:.2f} of "
            f"${budget:.2f}). Add budget and continue, or wrap up with what is left?"
        )
        board.add_decision(
            run["id"],
            kind="budget",
            question=question,
            options=[*_add_options(budget), WRAP_OPTION],
            default_option=WRAP_OPTION,
            timeout_seconds=BUDGET_DECISION_SECONDS,
            detail={"budget": budget, "spent": cost, "custom_amount": True},
        )
        if run["mode"] == "mission":
            board.add_event(run["id"], actor="main", kind="budget", summary=question)
        _pause(run, "budget")

    def _budget_answer(run: dict[str, Any]) -> None:
        """A run paused at 90%: continue with more budget, or resume to wrap up."""
        for decision in board.expired_decisions(run["id"]):
            board.answer_decision(decision["id"], decision["default_option"], by="timeout")
        for decision in board.unhandled_decisions(run["id"]):
            if decision["kind"] != "budget":
                continue
            board.mark_handled(decision["id"])
            target = store.get_target(run["target_id"])
            if target is None:
                _finish_paused(run, "stopped")
                return
            match = ADD_PATTERN.match(str(decision.get("answer") or ""))
            if match:
                budget = round(float(run.get("budget_usd") or 0) + float(match.group(1)), 2)
                store.update_run(run["id"], budget_usd=budget)
                if run["mode"] == "mission":
                    board.add_event(
                        run["id"],
                        actor="main",
                        kind="extend",
                        summary=f"Budget raised to ${budget:.2f}; continuing.",
                    )
                _launch({**run, "budget_usd": budget}, target)
            else:
                if run["mode"] == "mission":
                    by = "operator" if decision["answered_by"] == "operator" else "timeout"
                    board.add_event(
                        run["id"],
                        actor="main",
                        kind="budget",
                        summary=f"Wrapping up with the remaining budget ({by}).",
                    )
                _launch(run, target, note=WRAP_NOTE)
            return

    # -- on-demand Sentinel (v0.9.0a) ------------------------------------------------

    def _verify_task(run: dict[str, Any]) -> dict[str, Any] | None:
        """The verify run's task on its parent run's Grid (its Blackboard identity)."""
        parent_id = str(run.get("parent_run_id") or "")
        retest = retest_key(run) is not None
        for task in board.tasks(parent_id) if parent_id else []:
            if task.get("handle") != run["id"]:
                continue
            if retest and str(task.get("note") or "").startswith(RETEST_PREFIX):
                return task
            if not retest and verify_finding_of(task):
                return task
        return None

    def _parent_run_dirs(parent: dict[str, Any], finding: dict[str, Any]) -> list[Path]:
        """Where the parent run's agents wrote their logs (blackboard: the worker's)."""
        dirs: list[Path] = []
        if parent["mode"] == "blackboard" and finding.get("task_id"):
            found = missions.worker_run_dir(parent["id"], str(finding["task_id"]))
            if found is not None:
                dirs.append(found)
        main = find_run_dir(data / "runs" / parent["id"])
        if main is not None:
            dirs.append(main)
        return dirs

    def _verify_session(run: dict[str, Any], spec: Any) -> None:
        """Give a verify run its brief and a Blackboard token on the parent's Grid."""
        if retest_key(run) is not None:
            _retest_session(run, spec)
            return
        parent = store.get_run(str(run.get("parent_run_id") or ""))
        finding = board.get_finding(str(run.get("verify_finding_id") or ""))
        if parent is None or finding is None or finding["run_id"] != parent["id"]:
            raise RuntimeError("the finding to verify is gone")
        spec.files[BRIEF_FILE] = build_brief(
            board, parent, finding, _parent_run_dirs(parent, finding)
        )
        task = _verify_task(run)
        if task is None:
            task = board.add_task(
                parent["id"],
                title=f"{ROLE_LABELS['verifier']}: {finding['title']}",
                objective=(
                    "Verify this finding with a Safe PoC (operator request): "
                    f"{finding['title']} at {finding.get('endpoint') or '?'}"
                ),
                role="verify",
                turn_budget=int(run["max_turns"] or VERIFY_TURNS),
                created_by="operator",
            )
            board.update_task(task["id"], note=f"{VERIFY_NOTE}{finding['id']}", handle=run["id"])
            token = board.claim(task["id"])
        else:
            token = secrets.token_urlsafe(24)
            board.update_task(task["id"], status="in_progress", token=token, ended_at=None)
        if token is None:
            raise RuntimeError("could not claim the verify task")
        spec.env.update(
            {
                VERIFY_ENV: "1",
                URL_ENV: f"{internal_url()}/api/worker/{task['id']}",
                TOKEN_ENV: token,
                TASK_FILE_ENV: str(spec.workdir / BRIEF_FILE),
            }
        )

    def _register_row(target_id: str, fkey: str) -> dict[str, Any] | None:
        """One finding of the target's register, with its full report when the run is kept."""
        row = next(
            (r for r in register(runs_of(target_id=target_id), _ACTIVE) if r["fkey"] == fkey),
            None,
        )
        if row is None:
            return None
        run_dir = find_run_dir(data / "runs" / str(row.get("run_id") or ""))
        report_id = str(row.get("id") or "").rpartition(":")[2]
        for vuln in read_vulnerabilities(run_dir) if run_dir else []:
            if str(vuln.get("id") or "") == report_id:
                return {**vuln, **row}
        return row

    def _retest_session(run: dict[str, Any], spec: Any) -> None:
        """A retest run (v0.9.0h): its brief, and a task on the finding's run for its token."""
        key = retest_key(run) or ""
        row = _register_row(run["target_id"], key)
        if row is None:
            raise RuntimeError("the finding to retest is gone")
        spec.files[BRIEF_FILE] = retest_brief(
            row, evidence.rows(run["target_id"], key, with_blobs=True)
        )
        task = _verify_task(run)
        if task is None:
            task = board.add_task(
                str(run["parent_run_id"]),
                title=f"Retest: {row.get('title')}",
                objective=f"Retest after a fix: {row.get('title')} at {row.get('endpoint') or '?'}",
                role="verify",
                turn_budget=int(run["max_turns"] or VERIFY_TURNS),
                created_by="operator",
            )
            board.update_task(task["id"], note=f"{RETEST_PREFIX}{key}", handle=run["id"])
            token = board.claim(task["id"])
        else:
            token = secrets.token_urlsafe(24)
            board.update_task(task["id"], status="in_progress", token=token, ended_at=None)
        if token is None:
            raise RuntimeError("could not claim the retest task")
        spec.env.update(
            {
                VERIFY_ENV: "1",
                RETEST_ENV: "1",
                URL_ENV: f"{internal_url()}/api/worker/{task['id']}",
                TOKEN_ENV: token,
                TASK_FILE_ENV: str(spec.workdir / BRIEF_FILE),
            }
        )

    def _close_retest(run: dict[str, Any], task: dict[str, Any], status: str) -> None:
        """The retest run ended. No result = inconclusive; the finding stays on retest."""
        if board.handoff_for(task["id"]) is None:
            board.write_handoff(
                task,
                status="blocked" if status == "failed" else "partial",
                summary=f"No retest result: the run {status}.",
                tried=[],
                next_steps=["Retest again"],
                source="auto",
            )
            key = retest_key(run) or ""
            _set_retest_state(
                run["target_id"], key, "inconclusive", f"the retest run {status}", run["id"]
            )
        handoff = board.handoff_for(task["id"]) or {}
        board.update_task(
            task["id"],
            status=handoff.get("status") or "done",
            ended_at=now(),
            token=None,
            cost_usd=float(run.get("cost_usd") or 0),
        )

    def _set_retest_state(
        target_id: str, key: str, outcome: str, summary: str, run_id: str
    ) -> dict[str, Any]:
        status = RETEST_OUTCOMES[outcome]
        stamp = now()[:16].replace("T", " ")
        note = f"Retest {stamp} ({run_id}): {outcome.replace('_', ' ')}. {summary}".strip()
        return store.set_finding_state(target_id, key, status, _clip_line(note, 1000))

    def _start_queued_verify(run: dict[str, Any]) -> None:
        """Start the oldest waiting verify run of a target once nothing else runs there."""
        target = store.get_target(run["target_id"])
        if target is None:
            store.update_run(run["id"], status="failed", error="target deleted", ended_at=now())
            return
        others = [r for r in store.list_runs(target_id=run["target_id"]) if r["id"] != run["id"]]
        if any(
            r["status"] in _ACTIVE and (r["handle"] or r["mode"] != VERIFY_MODE) for r in others
        ):
            return  # a mission (or another Sentinel) is still busy on this target
        waiting = [r for r in others if r["mode"] == VERIFY_MODE and r["status"] == "queued"]
        if any(str(r["created_at"]) < str(run["created_at"]) for r in waiting):
            return  # first come, first served
        if not in_window(target.get("test_window")):
            if run.get("pause_reason") != "window":
                store.update_run(run["id"], pause_reason="window")
            return
        try:
            _launch(run, target)
        except Exception as exc:
            logger.exception("verify run %s could not start", run["id"])
            failed = {"status": "failed", "error": str(exc)[:500], "ended_at": now()}
            store.update_run(run["id"], **failed)
            _verify_sync({**run, **failed}, None, "failed")

    def _verify_sync(run: dict[str, Any], run_dir: Path | None, status: str | None) -> None:
        """A verify run's reports -> its parent run; close its Grid task when it ends."""
        task = _verify_task(run)
        if retest_key(run) is not None:
            if status is not None and task is not None:
                _close_retest(run, task, status)
            return
        if status is not None and task is not None:
            _close_verify(run, task, run_dir, status)
        parent = store.get_run(str(run.get("parent_run_id") or ""))
        if parent is None:
            return
        verdict = (board.get_finding(str(run.get("verify_finding_id") or "")) or {}).get("verdict")
        mark = verdict if verdict in ("verified", "false_positive", "unverified") else "reported"
        prefix = f"{run['id']}:"
        filed = compact_findings(read_vulnerabilities(run_dir)) if run_dir is not None else []
        mine = [{**f, "id": prefix + str(f["id"]), "verification": mark} for f in filed]
        kept = [f for f in parent["findings"] if not str(f.get("id") or "").startswith(prefix)]
        if parent["mode"] == "mission":
            marks = missions.verification(parent["id"])
            kept = [
                {**f, "verification": marks.get(str(f.get("id")), f.get("verification"))}
                for f in kept
            ]
        merged = kept + mine
        if merged != parent["findings"]:
            store.update_run(parent["id"], findings=merged)

    def _close_verify(
        run: dict[str, Any], task: dict[str, Any], run_dir: Path | None, status: str
    ) -> None:
        """The verify run ended: no verdict = unverified; the task gets its Relay."""
        if run_dir is not None:
            missions._spooled(task, run_dir)  # a verdict the API missed while it was down
        finding_id = str(run.get("verify_finding_id") or "")
        finding = board.get_finding(finding_id)
        if (
            finding is not None
            and finding.get("verify_run_id") == run["id"]
            and not finding.get("verdict")
        ):
            why = {
                "stopped": "The operator stopped the Sentinel",
                "failed": "The Sentinel run failed",
            }.get(status, "The Sentinel ended")
            board.set_verdict(finding_id, "unverified", note=f"{why} before giving a verdict.")
            board.add_event(
                task["run_id"],
                actor="verifier",
                kind="verify",
                summary=f"{finding['title']}: unverified ({why.lower()})",
                detail={"finding_id": finding_id, "on_demand": True},
            )
        if board.handoff_for(task["id"]) is None:
            board.write_handoff(
                task,
                status="blocked" if status == "failed" else "partial",
                summary=f"No verdict: the run {status}.",
                tried=[],
                next_steps=["Send a Sentinel again"],
                blocker=(
                    (log_tail(data / "runs" / run["id"], 4) or "run failed")
                    if status == "failed"
                    else None
                ),
                source="auto",
            )
        handoff = board.handoff_for(task["id"]) or {}
        board.update_task(
            task["id"],
            status=handoff.get("status") or "done",
            ended_at=now(),
            token=None,
            cost_usd=float(run.get("cost_usd") or 0),
        )

    def poll_loop() -> None:
        while not stop_event.wait(poll_seconds):
            try:
                sync_runs()
            except Exception:
                logger.exception("run sync failed")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        admin.announce()  # no password yet: print the setup token to the log
        thread = threading.Thread(target=poll_loop, name="senko-run-sync", daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop_event.set()
            notifier.close()
            store.close()

    app = FastAPI(
        title="Senko API",
        version="0.9.1",
        lifespan=lifespan,
        default_response_class=CleanJSONResponse,
    )
    app.state.store = store
    app.state.missions = missions
    app.state.sync_runs = sync_runs
    app.state.notifier = notifier
    admin = AdminAuth(store, data)
    app.state.admin = admin

    def _ui_hosts() -> list[str]:
        url = str((store.get_setting("notifications") or {}).get("public_url") or "")
        return [urlsplit(url).netloc] if url else []

    hosts = HostPolicy(live=_ui_hosts)

    @app.middleware("http")
    async def require_admin(request: Request, call_next: Any) -> Any:
        """The API answers only signed-in browsers (and nobody before the first password)."""
        worker = request.url.path.startswith("/api/worker/")  # token-authenticated containers
        if not worker and not hosts.allows_host(request.headers.get("host")):
            # DNS rebinding guard (v0.9.0f, audit M4).
            return JSONResponse(
                {"detail": f"unknown Host; add it to {ALLOWED_ENV} to use this name"},
                status_code=421,
            )
        if hosts.cross_site(
            request.method,
            request.url.path,
            request.headers.get("host"),
            request.headers.get("origin"),
            request.headers.get("sec-fetch-site"),
        ):
            return JSONResponse({"detail": "cross-site request refused"}, status_code=403)
        if (
            needs_login(request.url.path)
            and not admin.is_open()
            and not admin.valid(request.cookies.get(SESSION_COOKIE))
        ):
            detail = "setup required" if admin.setup_required() else "login required"
            return JSONResponse({"detail": detail}, status_code=401)
        return await call_next(request)

    def _mask_run(run: dict[str, Any]) -> dict[str, Any]:
        """A run as the browser sees it: secrets masked in findings and errors (M3)."""
        return dict(redact(run, load_redactions(data / "runs" / run["id"])))

    def runs_of(**where: str) -> list[dict[str, Any]]:
        """Runs (newest first) whose cached findings carry the operator's status (masked)."""
        runs = store.list_runs(**where)
        states = store.finding_states(sorted({r["target_id"] for r in runs}))
        return [_mask_run(r) for r in annotate_runs(runs, states)]

    # -- admin password (STEP 8) ----------------------------------------------

    def _client(request: Request) -> str:
        return request.client.host if request.client else "?"

    def _set_cookie(request: Request, response: Response) -> None:
        response.set_cookie(
            SESSION_COOKIE,
            admin.issue(),
            max_age=int(admin.status(None)["session_hours"] * 3600),
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
            path="/",
        )

    @app.get("/api/auth/status")
    def auth_status(request: Request) -> dict[str, Any]:
        return admin.status(request.cookies.get(SESSION_COOKIE))

    @app.post("/api/auth/login")
    def login(body: LoginIn, request: Request, response: Response) -> dict[str, Any]:
        client = _client(request)
        wait = admin.wait_seconds(client)
        if wait > 0:
            raise HTTPException(
                status_code=429, detail=f"Too many wrong passwords. Try again in {int(wait) + 1} s."
            )
        if not admin.enabled():
            if admin.is_open():
                return admin.status(None)
            raise HTTPException(
                status_code=409, detail="No admin password yet: set one with the setup token."
            )
        if not admin.check(body.password):
            admin.failed(client)
            raise HTTPException(status_code=401, detail="Wrong password.")
        admin.succeeded(client)
        _set_cookie(request, response)
        return {**admin.status(None), "authenticated": True}

    # -- acceptable use policy ------------------------------------------------

    @app.get("/api/aup")
    def aup_status() -> dict[str, Any]:
        return terms.status(store)

    @app.post("/api/aup/accept")
    def aup_accept(body: AupIn, request: Request) -> dict[str, Any]:
        if not body.agree:
            raise HTTPException(status_code=422, detail="Tick the box to accept the policy.")
        try:
            return terms.accept(store, body.version, _client(request))
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    def _require_aup() -> None:
        if not terms.status(store)["accepted"]:
            raise HTTPException(status_code=403, detail=terms.NOT_ACCEPTED)

    @app.post("/api/auth/logout")
    def logout(response: Response) -> dict[str, Any]:
        response.delete_cookie(SESSION_COOKIE, path="/")
        return {**admin.status(None), "authenticated": not admin.enabled()}

    def _require_current(request: Request, current: str, setup_token: str) -> None:
        if not admin.enabled():
            if admin.open_allowed():
                return
            # First password: only whoever can read the server log (or data dir) may set it.
            client = _client(request)
            if admin.wait_seconds(client) > 0 or not admin.check_setup_token(setup_token):
                admin.failed(client)
                raise HTTPException(
                    status_code=422,
                    detail=[
                        {
                            "field": "setup_token",
                            "message": "Wrong setup token. Find it in the server log "
                            "(docker compose logs api) or the admin-setup-token file.",
                        }
                    ],
                )
            admin.succeeded(client)
            return
        if not admin.valid(request.cookies.get(SESSION_COOKIE)):
            raise HTTPException(status_code=401, detail="login required")
        client = _client(request)
        if admin.wait_seconds(client) > 0 or not admin.check(current):
            admin.failed(client)
            raise HTTPException(
                status_code=422,
                detail=[{"field": "current", "message": "The current password is wrong."}],
            )
        admin.succeeded(client)

    @app.put("/api/auth/password")
    def set_password(body: PasswordIn, request: Request, response: Response) -> dict[str, Any]:
        """Set the first password (no login yet) or change it (needs the current one)."""
        _require_current(request, body.current, body.setup_token)
        try:
            admin.set_password(body.new)
        except AdminError as exc:
            raise HTTPException(
                status_code=422, detail=[{"field": "new", "message": str(exc)}]
            ) from exc
        _set_cookie(request, response)  # the new key signed everyone else out
        return {**admin.status(None), "authenticated": True}

    @app.delete("/api/auth/password")
    def clear_password(body: PasswordIn, request: Request, response: Response) -> dict[str, Any]:
        _require_current(request, body.current, body.setup_token)
        try:
            admin.clear_password()
        except AdminError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        response.delete_cookie(SESSION_COOKIE, path="/")
        admin.announce()  # locked again until a new password: print a new setup token
        return admin.status(None)

    # -- meta / settings ---------------------------------------------------

    @app.get("/api/meta")
    def meta() -> dict[str, Any]:
        return {
            "guard_templates": [{"id": k, **v} for k, v in TEMPLATES.items()],
            "run_levels": [{"id": k, **v} for k, v in RUN_LEVELS.items()],
            "thinking_levels": list(THINKING_LEVELS),
            "providers": list(PROVIDERS),
            "otp_modes": list(OTP_MODES),
            "notify_min_severities": list(MIN_SEVERITIES),
            "run_modes": list(NEW_RUN_MODES),
            "finding_statuses": [{"id": k, "label": STATUS_LABELS[k]} for k in STATUSES],
            "board_roles": list(ROLES),
            "database": store.db.kind,
            "sources": {
                "root": str(src_root),
                # How the operator knows the folder (the host path behind /sources).
                "label": os.environ.get("SENKO_SOURCES_LABEL", "").strip() or str(src_root),
                "exists": src_root.is_dir(),
            },
        }

    @app.get("/api/sources")
    def list_sources(path: str = "") -> dict[str, Any]:
        """Sub-folders of the sources folder, for the whitebox Browse dialog."""
        try:
            return browse(path, src_root)
        except SourceError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/sources/upload", status_code=201)
    async def upload_source(request: Request) -> dict[str, Any]:
        """Store uploaded source code under ``<sources>/<tenant>/<name>``.

        multipart form: ``kind`` = ``zip`` (one ``file``) or ``folder`` (``files`` +
        ``paths``, the browser's relative path of each file, in the same order),
        optional ``tenant_id`` and ``name``.
        """
        _, max_files = upload_limits()
        form = await request.form(max_files=max_files + 1, max_fields=max_files + 10)
        try:
            tenant_id = str(form.get("tenant_id") or "")
            tenant = store.get_tenant(tenant_id) if tenant_id else None
            tenant_name = tenant["name"] if tenant else None
            name = str(form.get("name") or "").strip() or None
            kind = str(form.get("kind") or "zip")
            if kind == "zip":
                upload = form.get("file")
                if upload is None or isinstance(upload, str):
                    raise HTTPException(status_code=422, detail="Choose a ZIP file.")
                if name is None and upload.filename:
                    name = Path(upload.filename.replace("\\", "/")).stem
                rel, count = await asyncio.to_thread(
                    save_zip, upload.file, src_root, tenant_name, name
                )
            elif kind == "folder":
                files = [f for f in form.getlist("files") if not isinstance(f, str)]
                paths = [str(p) for p in form.getlist("paths")]
                if len(paths) != len(files):
                    raise HTTPException(status_code=422, detail="paths must match files")
                items = [(p, f.file) for p, f in zip(paths, files, strict=True)]
                rel, count = await asyncio.to_thread(save_files, items, src_root, tenant_name, name)
            else:
                raise HTTPException(status_code=422, detail="kind must be zip or folder")
        except SourceError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        finally:
            await form.close()
        return {"path": rel, "files": count}

    @app.get("/api/sources/download")
    def download_source(path: str) -> FileResponse:
        """A source folder as a ZIP."""
        try:
            archive, filename = zip_folder(path, src_root)
        except SourceError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return FileResponse(
            archive,
            media_type="application/zip",
            filename=filename,
            background=BackgroundTask(archive.unlink, missing_ok=True),
        )

    @app.get("/api/settings/llm")
    def get_llm() -> dict[str, Any]:
        return public_settings(llm_settings())

    @app.put("/api/settings/llm")
    def put_llm(body: LlmSettingsIn) -> dict[str, Any]:
        return public_settings(update_profile(llm_settings(), body))

    @app.post("/api/settings/llm/fetch-models")
    def fetch(body: FetchModelsIn) -> dict[str, Any]:
        return public_settings(fetch_into(llm_settings(), body))

    # -- saved guard templates (presets for the target form) --------------------

    guards_lock = threading.RLock()

    def guard_templates() -> list[dict[str, Any]]:
        return guards.load(store.get_setting(guards.SETTING_KEY))

    def _save_guard(template_id: str, body: GuardTemplateIn) -> dict[str, Any]:
        with guards_lock:
            try:
                items, saved = guards.upsert(
                    guard_templates(), template_id, body.model_dump(), now()
                )
            except guards.GuardTemplateError as exc:
                raise HTTPException(
                    status_code=422, detail=[{"field": exc.field, "message": str(exc)}]
                ) from exc
            store.set_setting(guards.SETTING_KEY, items)
        return saved

    @app.get("/api/guard-templates")
    def list_guard_templates() -> list[dict[str, Any]]:
        return guard_templates()

    @app.post("/api/guard-templates", status_code=201)
    def create_guard_template(body: GuardTemplateIn) -> dict[str, Any]:
        return _save_guard(new_id("grd"), body)

    @app.put("/api/guard-templates/{template_id}")
    def put_guard_template(template_id: str, body: GuardTemplateIn) -> dict[str, Any]:
        if not any(t["id"] == template_id for t in guard_templates()):
            raise HTTPException(status_code=404, detail="guard template not found")
        return _save_guard(template_id, body)

    @app.delete("/api/guard-templates/{template_id}", status_code=204)
    def delete_guard_template(template_id: str) -> None:
        with guards_lock:
            items = guard_templates()
            rest = [t for t in items if t["id"] != template_id]
            if len(rest) == len(items):
                raise HTTPException(status_code=404, detail="guard template not found")
            store.set_setting(guards.SETTING_KEY, rest)

    # -- web search for the agents ---------------------------------------------

    def search_env(run_openrouter: bool) -> dict[str, str]:
        return websearch.engine_env(
            store.get_setting(websearch.SETTING_KEY), run_openrouter, get_profile
        )

    @app.get("/api/settings/web-search")
    def get_web_search() -> dict[str, Any]:
        return websearch.public(store.get_setting(websearch.SETTING_KEY))

    @app.put("/api/settings/web-search")
    def put_web_search(body: WebSearchIn) -> dict[str, Any]:
        if body.profile_id and get_profile(body.profile_id) is None:
            raise HTTPException(status_code=422, detail="that LLM profile does not exist")
        try:
            merged = websearch.merge(
                store.get_setting(websearch.SETTING_KEY),
                body.model_dump(),
                api_key=body.api_key,
                clear=body.api_key_clear,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=422, detail=[{"field": "searxng_url", "message": str(exc)}]
            ) from exc
        store.set_setting(websearch.SETTING_KEY, merged)
        return websearch.public(merged)

    # -- notifications (Discord) ----------------------------------------------

    @app.get("/api/notifications")
    def get_notifications() -> dict[str, Any]:
        return notifier.public()

    @app.put("/api/notifications")
    def put_notifications(body: NotificationsIn) -> dict[str, Any]:
        try:
            update = {
                "enabled": body.enabled,
                "min_severity": body.min_severity,
                "on_run_finished": body.on_run_finished,
                "on_run_failed": body.on_run_failed,
                "mention": clean_mention(body.mention),
                "public_url": clean_public_url(body.public_url),
            }
            notifier.save(update, webhook_url=body.webhook_url, clear=body.webhook_clear)
        except NotifyError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return notifier.public()

    @app.post("/api/notifications/test")
    def test_notification(body: NotifyTestIn) -> dict[str, Any]:
        """Post a test message (to an unsaved URL when given, else the stored one)."""
        try:
            overrides: dict[str, Any] = {}
            if body.mention is not None:
                overrides["mention"] = clean_mention(body.mention)
            if body.public_url is not None:
                overrides["public_url"] = clean_public_url(body.public_url)
            notifier.test(body.webhook_url or None, overrides)
        except NotifyError as exc:
            status = 422 if isinstance(exc, SettingError) else 502
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        return {"ok": True, **notifier.public()}

    @app.get("/api/llm/profiles")
    def list_profiles() -> dict[str, Any]:
        stored = load_profiles()
        return {
            "default_id": stored["default_id"],
            "profiles": [public_settings(p) for p in stored["profiles"]],
        }

    @app.post("/api/llm/profiles", status_code=201)
    def create_profile(body: LlmProfileIn) -> dict[str, Any]:
        data = body.model_dump()
        data["api_key"] = data["api_key"] or ""
        return public_settings(save_profile(new_profile(new_id("llm"), body.name.strip(), data)))

    @app.put("/api/llm/profiles/{profile_id}")
    def put_profile(profile_id: str, body: LlmProfileIn) -> dict[str, Any]:
        current = {**profile_or_404(profile_id), "name": body.name.strip()}
        return public_settings(update_profile(current, body))

    @app.post("/api/llm/profiles/{profile_id}/fetch-models")
    def fetch_profile(profile_id: str, body: FetchModelsIn) -> dict[str, Any]:
        return public_settings(fetch_into(profile_or_404(profile_id), body))

    @app.post("/api/llm/ping")
    def ping_profile(body: LlmPingIn) -> dict[str, Any]:
        """Ping - Pong: one tiny request to the model with the form's values."""
        current = profile_or_404(body.profile_id) if body.profile_id else dict(DEFAULT_SETTINGS)
        model = body.default_model.strip()
        if not model:
            raise HTTPException(
                status_code=422,
                detail=[{"field": "default_model", "message": "Choose a default model first."}],
            )
        settings = {
            **current,
            **body.model_dump(exclude={"profile_id"}),
            "api_key": _key_for(current, body.gateway_url, body.api_key),
        }
        try:
            return ping_llm(runner, settings, model)
        except CheckError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/llm/profiles/{profile_id}/default")
    def default_profile(profile_id: str) -> dict[str, Any]:
        profile_or_404(profile_id)
        with profiles_lock:
            store.set_setting(PROFILES_KEY, {**load_profiles(), "default_id": profile_id})
        return list_profiles()

    @app.delete("/api/llm/profiles/{profile_id}", status_code=204)
    def delete_profile(profile_id: str) -> None:
        profile_or_404(profile_id)
        with profiles_lock:
            stored = load_profiles()
            rest = [p for p in stored["profiles"] if p["id"] != profile_id]
            if not rest:
                raise HTTPException(status_code=409, detail="keep at least one LLM profile")
            default_id = stored["default_id"]
            if default_id == profile_id:
                default_id = rest[0]["id"]
            store.set_setting(PROFILES_KEY, {"default_id": default_id, "profiles": rest})

    # -- skills (global: apply to every run of every tenant) ----------------------

    skills_lock = threading.RLock()

    def disabled_skills() -> list[str]:
        stored = store.get_setting(SKILLS_KEY) or {}
        return [str(k) for k in stored.get("disabled") or []]

    def set_disabled(keys: set[str]) -> None:
        store.set_setting(SKILLS_KEY, {"disabled": sorted(keys)})

    def skills_payload() -> dict[str, Any]:
        items = list_skills(data, disabled_skills())
        return {
            "skills": items,
            "custom_count": sum(1 for s in items if s["source"] == "custom"),
            "disabled_count": sum(1 for s in items if not s["enabled"]),
            "running_runs": sum(1 for r in store.list_runs() if r["status"] in _ACTIVE),
        }

    def skill_key(category: str, name: str) -> str:
        key = f"{category}/{name}"
        if find_skill(data, key) is None:
            raise HTTPException(status_code=404, detail="skill not found")
        return key

    @app.get("/api/skills")
    def get_skills() -> dict[str, Any]:
        return skills_payload()

    @app.get("/api/skills/{category}/{name}")
    def get_skill(category: str, name: str) -> dict[str, Any]:
        skill = read_skill(data, skill_key(category, name), disabled_skills())
        if skill is None:
            raise HTTPException(status_code=404, detail="skill not found")
        return skill

    @app.put("/api/skills/{category}/{name}/enabled")
    def toggle_skill(category: str, name: str, body: SkillToggleIn) -> dict[str, Any]:
        key = skill_key(category, name)
        with skills_lock:
            current = read_skill(data, key, disabled_skills())
            if current is not None and current["locked"] and not body.enabled:
                raise HTTPException(
                    status_code=409, detail="every agent needs this skill; it cannot be disabled"
                )
            keys = set(disabled_skills())
            if body.enabled:
                keys.discard(key)
            else:
                keys.add(key)
            set_disabled(keys)
        return skills_payload()

    @app.post("/api/skills", status_code=201)
    def add_skill(body: SkillIn) -> dict[str, Any]:
        key = f"{body.category}/{body.name}"
        with skills_lock:
            existing = find_skill(data, key)
            if existing is not None and existing[1] == "custom" and not body.replace:
                raise HTTPException(
                    status_code=409, detail=f"custom skill {key} exists; confirm to replace it"
                )
            try:
                text = validate_custom(
                    data, body.category, body.name, body.description, body.content
                )
            except SkillError as exc:
                raise HTTPException(
                    status_code=422,
                    detail=[{"loc": ["body", exc.field], "msg": str(exc), "type": "value_error"}],
                ) from exc
            save_custom(data, body.category, body.name, text)
        logger.info("custom skill saved: %s (global, all runs)", key)
        skill = read_skill(data, key, disabled_skills())
        return skill or {}

    @app.delete("/api/skills/{category}/{name}", status_code=204)
    def remove_skill(category: str, name: str) -> None:
        key = skill_key(category, name)
        with skills_lock:
            if not delete_custom(data, key):
                raise HTTPException(status_code=409, detail="built-in skills can only be disabled")
            set_disabled(set(disabled_skills()) - {key})
        logger.info("custom skill deleted: %s", key)

    # -- instructions ---------------------------------------------------------

    @app.post("/api/instructions/parse")
    def parse(body: InstructionIn) -> dict[str, Any]:
        parsed = parse_instruction(body.text)
        draft = {
            **parsed,
            "guard_template": parsed["guard_template"] or "strict",
            "run_level": parsed["run_level"] or "med",
            "model": parsed["model"] or llm_settings().get("default_model") or "",
            "bulk": len(parsed["scope"]) > 1,
        }
        # The headings the text really filled in: the form keeps its other fields.
        given = [key for key, value in parsed.items() if value]
        return {"target": draft, "problems": validate_target(draft), "given": given}

    # -- tenants ----------------------------------------------------------------

    def _tenant_or_404(tenant_id: str) -> dict[str, Any]:
        tenant = store.get_tenant(tenant_id)
        if tenant is None:
            raise HTTPException(status_code=404, detail="tenant not found")
        return tenant

    @app.get("/api/tenants")
    def list_tenants() -> list[dict[str, Any]]:
        return [
            tenant_summary(t, store.list_targets(t["id"]), runs_of(tenant_id=t["id"]))
            for t in store.list_tenants()
        ]

    @app.post("/api/tenants", status_code=201)
    def create_tenant(body: TenantIn) -> dict[str, Any]:
        data = body.model_dump()
        data["name"] = data["name"].strip()
        if not data["name"]:
            raise HTTPException(
                status_code=422, detail=[{"field": "name", "message": "Name the client."}]
            )
        return store.create_tenant(data)

    @app.get("/api/tenants/{tenant_id}")
    def get_tenant(tenant_id: str) -> dict[str, Any]:
        tenant = _tenant_or_404(tenant_id)
        return tenant_summary(tenant, store.list_targets(tenant_id), runs_of(tenant_id=tenant_id))

    @app.put("/api/tenants/{tenant_id}")
    def update_tenant(tenant_id: str, body: TenantIn) -> dict[str, Any]:
        _tenant_or_404(tenant_id)
        return store.update_tenant(tenant_id, body.model_dump()) or {}

    @app.delete("/api/tenants/{tenant_id}", status_code=204)
    def delete_tenant(tenant_id: str) -> None:
        _tenant_or_404(tenant_id)
        if any(r["status"] in _ACTIVE for r in store.list_runs(tenant_id=tenant_id)):
            raise HTTPException(status_code=409, detail="stop the tenant's runs first")
        store.delete_tenant(tenant_id)

    @app.get("/api/tenants/{tenant_id}/dashboard")
    def dashboard(tenant_id: str, days: int = 30) -> dict[str, Any]:
        tenant = _tenant_or_404(tenant_id)
        return tenant_dashboard(
            tenant,
            store.list_targets(tenant_id),
            runs_of(tenant_id=tenant_id),
            days=max(7, min(days, 365)),
        )

    # -- targets ----------------------------------------------------------------

    def _target_or_404(target_id: str) -> dict[str, Any]:
        target = store.get_target(target_id)
        if target is None:
            raise HTTPException(status_code=404, detail="target not found")
        return target

    @app.get("/api/tenants/{tenant_id}/targets")
    def list_targets(tenant_id: str) -> list[dict[str, Any]]:
        _tenant_or_404(tenant_id)
        runs = runs_of(tenant_id=tenant_id)
        return [
            target_summary(t, [r for r in runs if r["target_id"] == t["id"]])
            for t in store.list_targets(tenant_id)
        ]

    def clean_target(
        body: TargetIn, stored_auth: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Validated target fields, plus its merged authentication settings."""
        data = body.model_dump(exclude={"auth", "auth_clear"})
        data["scope"] = [s.strip() for s in data["scope"] if s.strip()]
        data["exclude"] = [s.strip() for s in data["exclude"] if s.strip()]
        data["llm_profile_id"] = data["llm_profile_id"] or None
        profile = get_profile(data["llm_profile_id"])
        data["model"] = data["model"] or (profile or {}).get("default_model") or ""
        data["name"] = data["name"].strip() or (data["scope"][0] if data["scope"] else "")
        problems = validate_target(data)
        if profile is None:
            problems.append(
                {"field": "llm_profile_id", "message": "That LLM profile no longer exists."}
            )
        known = {p["id"] for p in load_profiles()["profiles"]}
        main_id = (profile or {}).get("id")
        data["llm_fallbacks"] = [
            p for p in dict.fromkeys(data["llm_fallbacks"]) if p and p != main_id
        ]
        if any(p not in known for p in data["llm_fallbacks"]):
            problems.append(
                {"field": "llm_fallbacks", "message": "A backup LLM profile no longer exists."}
            )
        if len(data["scope"]) > 1 and not data["bulk"]:
            problems.append(
                {"field": "scope", "message": "One target at a time. Tick Bulk to add several."}
            )
        if data["scope"] and not engine_targets(data["scope"]):
            problems.append(
                {"field": "scope", "message": "Add at least one URL, domain or IP (not only CIDR)."}
            )
        auth, auth_problems = merge_auth(
            stored_auth or empty_auth(),
            body.auth.model_dump() if body.auth else None,
            list(body.auth_clear),
        )
        problems += auth_problems
        try:
            data["source_dir"] = clean_rel(data["source_dir"])
            if data["whitebox"]:
                check_source(data["source_dir"], src_root)
        except SourceError as exc:
            problems.append({"field": "source_dir", "message": str(exc)})
        try:
            data["test_window"] = normalize_window(data.get("test_window"))
        except ValueError as exc:
            problems.append({"field": "test_window", "message": str(exc)})
        if data["whitebox"] and not data["name"]:  # code-only: name it after the folder
            data["name"] = data["source_dir"].rsplit("/", 1)[-1]
        if problems:
            raise HTTPException(status_code=422, detail=problems)
        return data, auth

    def whitebox_source(target: dict[str, Any]) -> Path | None:
        if not target.get("whitebox"):
            return None
        try:
            return check_source(target.get("source_dir"), src_root)
        except SourceError as exc:
            raise HTTPException(status_code=422, detail=f"Whitebox: {exc}") from exc

    @app.post("/api/targets/test")
    def test_target(body: TargetTestIn) -> dict[str, Any]:
        """Can a scan reach this target? Works before the target is saved; uses no LLM."""
        _require_aup()
        target = body.target.strip()
        exclude = [item.strip() for item in body.exclude if item.strip()]
        problem = target_problem(target, exclude)
        if problem:
            raise HTTPException(status_code=422, detail=[{"field": "scope", "message": problem}])
        try:
            return probe_target(runner, target, exclude)
        except CheckError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    @app.post("/api/tenants/{tenant_id}/targets", status_code=201)
    def create_target(tenant_id: str, body: TargetIn) -> dict[str, Any]:
        _tenant_or_404(tenant_id)
        data, auth = clean_target(body)
        created = store.create_target(tenant_id, data)
        store.set_target_auth(created["id"], auth)
        return _target_or_404(created["id"])

    @app.put("/api/targets/{target_id}")
    def update_target(target_id: str, body: TargetIn) -> dict[str, Any]:
        """Edit every field of a target. A run in progress keeps its old settings.

        Secret auth fields left out keep their stored value; ``auth_clear`` removes them.
        """
        _target_or_404(target_id)
        data, auth = clean_target(body, store.get_target_auth(target_id))
        store.update_target(target_id, data)
        store.set_target_auth(target_id, auth)
        return _target_or_404(target_id)

    @app.get("/api/targets/{target_id}")
    def get_target(target_id: str) -> dict[str, Any]:
        target = _target_or_404(target_id)
        runs = runs_of(target_id=target_id)
        tenant = store.get_tenant(target["tenant_id"]) or {}
        return {
            **target_summary(target, runs),
            "tenant_name": tenant.get("name"),
            "runs": [
                {k: v for k, v in r.items() if k != "findings"}
                | {"finding_count": len(r["findings"])}
                for r in runs
            ],
        }

    @app.delete("/api/targets/{target_id}", status_code=204)
    def delete_target(target_id: str) -> None:
        _target_or_404(target_id)
        if any(r["status"] in _ACTIVE for r in store.list_runs(target_id=target_id)):
            raise HTTPException(status_code=409, detail="stop the target's runs first")
        store.delete_target(target_id)

    @app.get("/api/targets/{target_id}/findings")
    def target_findings(
        target_id: str, run_id: str | None = None, view: str = "run"
    ) -> dict[str, Any]:
        """``view=run``: one run's findings (default: the current run).
        ``view=all``: every distinct finding over all runs (the finding register)."""
        _target_or_404(target_id)
        runs = runs_of(target_id=target_id)
        proofs = evidence.summary([target_id])
        if view == "all":
            rows = register(runs, _ACTIVE)
            _sentinel_links(rows, runs)
            _evidence_counts(rows, target_id, proofs)
            return {"run_id": None, "view": "all", "findings": rows}
        run = next((r for r in runs if r["id"] == run_id), None) if run_id else current_run(runs)
        if run is None:
            return {"run_id": None, "findings": []}
        # Findings kept from earlier runs (changed-files runs) name their own run.
        rows = [{"run_id": run["id"], **f} for f in run["findings"]]
        _sentinel_links(rows, runs)
        _evidence_counts(rows, target_id, proofs)
        return {"run_id": run["id"], "run_status": run["status"], "findings": rows}

    def _evidence_counts(
        rows: list[dict[str, Any]],
        target_id: str,
        proofs: dict[tuple[str, str], dict[str, Any]],
    ) -> None:
        """Findings tab: how many evidence links each finding has, and their roles."""
        for row in rows:
            row["evidence"] = proofs.get((target_id, str(row.get("fkey"))), {"count": 0})

    @app.get("/api/targets/{target_id}/findings/{fkey}/evidence")
    def finding_evidence(target_id: str, fkey: str) -> dict[str, Any]:
        """The requests and responses that prove one finding (v0.9.0e), masked."""
        _target_or_404(target_id)
        rows = evidence.rows(target_id, fkey, with_blobs=True)
        secrets_seen = _target_secrets(target_id, rows[0]["run_id"]) if rows else []
        # Runs may be deleted (evidence outlives them): mask the target's secrets too.
        secrets_seen += secret_values(store.get_target_auth(target_id))
        return {"fkey": fkey, "evidence": redact(rows, secrets_seen)}

    @app.post("/api/runs/{run_id}/traffic/{request_id}/attach")
    def attach_traffic(run_id: str, request_id: str, body: EvidenceAttachIn) -> dict[str, Any]:
        """Bind a recorded request to a finding of the same target as evidence."""
        run = _run_or_404(run_id)
        target = _target_or_404(run["target_id"])
        try:
            traffic = traffic_request(_run_dir_of(run_id), target, request_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="request not found") from exc
        if not traffic.get("raw"):
            raise HTTPException(
                status_code=409,
                detail="only the method and URL of this request were recorded, not its "
                "request and response, so it cannot be evidence",
            )
        finding = next(
            (
                {**f, "run_id": r["id"]}
                for r in runs_of(target_id=run["target_id"])
                for f in r["findings"]
                if f["fkey"] == body.fkey
            ),
            None,
        )
        if finding is None:
            raise HTTPException(status_code=404, detail="finding not found")
        added = evidence.attach(
            run=run, finding=finding, traffic=traffic, role=body.role, note=body.note.strip()
        )
        return {"attached": added, "fkey": body.fkey}

    @app.delete("/api/evidence/{evidence_id}")
    def remove_evidence(evidence_id: str) -> dict[str, Any]:
        """Unbind one evidence link; its snapshot stays in the evidence store."""
        if store.get_evidence(evidence_id) is None:
            raise HTTPException(status_code=404, detail="evidence not found")
        store.remove_evidence(evidence_id)
        return {"removed": evidence_id}

    def _sentinel_links(rows: list[dict[str, Any]], runs: list[dict[str, Any]]) -> None:
        """Findings tab: link each filed finding to its Grid finding (Verify button).

        Only Mission and Blackboard runs have a Grid. Reports a Sentinel filed itself
        (``<verify run>:<report>``) are already verified and get no link.
        """
        by_id = {r["id"]: r for r in runs}
        grids: dict[str, dict[str, dict[str, Any]]] = {}
        for row in rows:
            run = by_id.get(str(row.get("run_id") or ""))
            fid = str(row.get("id") or "")
            if (
                run is None
                or run["mode"] not in ("mission", "blackboard")
                or fid.startswith("run_")
            ):
                continue
            if run["id"] not in grids:
                refs: dict[str, dict[str, Any]] = {}
                for finding in board.findings(run["id"]):
                    for ref in str(finding.get("report_ref") or "").split():
                        refs[ref] = finding
                        if run["mode"] == "mission":
                            refs.setdefault(ref.rpartition(":")[2], finding)
                grids[run["id"]] = refs
            grid = grids[run["id"]].get(fid)
            if grid is None:
                continue
            info = _sentinel_info(grid, by_id.get(str(grid.get("verify_run_id") or "")))
            row["sentinel"] = {"run_id": run["id"], "finding_id": grid["id"], **info}

    @app.put("/api/targets/{target_id}/findings/{fkey}/status")
    def set_finding_status(target_id: str, fkey: str, body: FindingStatusIn) -> dict[str, Any]:
        """Track a finding across runs: open, retest, fixed, accepted risk, false positive."""
        _target_or_404(target_id)
        known = {f["fkey"] for r in runs_of(target_id=target_id) for f in r["findings"]}
        if fkey not in known:
            raise HTTPException(status_code=404, detail="finding not found")
        return store.set_finding_state(target_id, fkey, body.status, body.note.strip())

    def _named_register(target: dict[str, Any], tenant: dict[str, Any]) -> list[dict[str, Any]]:
        rows = register(runs_of(target_id=target["id"]), _ACTIVE)
        for row in rows:
            row["tenant_name"] = tenant.get("name")
            row["target_name"] = target.get("name")
        return rows

    def _csv(rows: list[dict[str, Any]], name: str) -> Response:
        return Response(
            content=to_csv(rows).encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{file_name(name, "csv")}"'},
        )

    @app.get("/api/targets/{target_id}/findings.csv")
    def target_findings_csv(target_id: str) -> Response:
        target = _target_or_404(target_id)
        tenant = store.get_tenant(target["tenant_id"]) or {}
        return _csv(_named_register(target, tenant), target["name"])

    @app.get("/api/tenants/{tenant_id}/findings.csv")
    def tenant_findings_csv(tenant_id: str) -> Response:
        tenant = _tenant_or_404(tenant_id)
        rows = [r for t in store.list_targets(tenant_id) for r in _named_register(t, tenant)]
        return _csv(rows, tenant["name"])

    # -- reports (STEP 9) ---------------------------------------------------------

    def _sentinel_source(run: dict[str, Any], finding_id: str) -> tuple[Path | None, str] | None:
        """``<verify run>:<report id>``: a report an on-demand Sentinel filed for ``run``."""
        prefix, sep, rest = finding_id.partition(":")
        if not sep or not prefix.startswith("run_"):
            return None
        child = store.get_run(prefix)
        if child is None or child.get("parent_run_id") != run["id"]:
            return (None, rest)
        return (find_run_dir(data / "runs" / child["id"]), rest)

    def _full_finding(run: dict[str, Any], finding_id: str) -> dict[str, Any]:
        """A finding's full write-up from its run dir, masked, or {}."""
        run_dir = find_run_dir(data / "runs" / run["id"])
        if (sentinel := _sentinel_source(run, finding_id)) is not None:
            run_dir, finding_id = sentinel
        elif run["mode"] == "blackboard":
            task_id, _, finding_id = finding_id.partition(":")
            run_dir = missions.worker_run_dir(run["id"], task_id)
        for vuln in read_vulnerabilities(run_dir) if run_dir else []:
            if isinstance(vuln, dict) and str(vuln.get("id")) == finding_id:
                return dict(masked(run["id"], vuln))
        return {}

    def _target_report(target: dict[str, Any], tenant: dict[str, Any]) -> TargetReport:
        runs = runs_of(target_id=target["id"])
        rows = register(runs, _ACTIVE)
        details: dict[str, dict[str, Any]] = {}
        for run in runs:  # newest first: the newest write-up still on disk wins
            for finding in run["findings"]:
                key = str(finding["fkey"])
                if not details.get(key):
                    details[key] = _full_finding(run, str(finding.get("id")))
        rows = [dict(masked(f["run_id"], f)) for f in rows]
        summary, summary_run = "", None
        for run in runs:
            if run["status"] in _ACTIVE:
                continue
            if run["mode"] == "blackboard":
                path = missions.report_path(run["id"])
                text = path.read_text(encoding="utf-8") if path.is_file() else ""
            else:
                run_dir = find_run_dir(data / "runs" / run["id"])
                text = read_report_markdown(run_dir) if run_dir else ""
            if text.strip():
                summary, summary_run = str(masked(run["id"], text)), run["id"]
                break
        secrets_seen = _target_secrets(target["id"], runs[0]["id"] if runs else "")
        secrets_seen += secret_values(store.get_target_auth(target["id"]))
        proofs = {
            str(f["fkey"]): redact(
                evidence.rows(target["id"], str(f["fkey"]), with_blobs=True), secrets_seen
            )
            for f in rows
            if not is_closed(f)
        }
        return TargetReport(
            target=target,
            tenant=tenant,
            runs=runs,
            register=rows,
            details=details,
            summary=summary,
            summary_run=summary_run,
            evidence=proofs,
        )

    def _report(markdown: str, name: str, fmt: str, download: bool) -> Response:
        if fmt not in ("md", "html"):
            raise HTTPException(status_code=404, detail="use .md or .html")
        disposition = "attachment" if download else "inline"
        headers = {"Content-Disposition": f'{disposition}; filename="{file_name(name, fmt)}"'}
        if fmt == "md":
            return Response(markdown, media_type="text/markdown; charset=utf-8", headers=headers)
        # No scripts in a report page, even if agent text tried to smuggle some in.
        headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'"
        return Response(
            to_html(markdown, f"Senko report: {name}"),
            media_type="text/html; charset=utf-8",
            headers=headers,
        )

    @app.get("/api/targets/{target_id}/report.{fmt}")
    def target_report(target_id: str, fmt: str, download: bool = True) -> Response:
        target = _target_or_404(target_id)
        tenant = store.get_tenant(target["tenant_id"]) or {}
        markdown = target_markdown(_target_report(target, tenant))
        return _report(markdown, target["name"], fmt, download)

    @app.get("/api/tenants/{tenant_id}/report.{fmt}")
    def tenant_report(tenant_id: str, fmt: str, download: bool = True) -> Response:
        tenant = _tenant_or_404(tenant_id)
        reps = [_target_report(t, tenant) for t in store.list_targets(tenant_id)]
        return _report(tenant_markdown(tenant, reps), tenant["name"], fmt, download)

    # -- runs ---------------------------------------------------------------

    @app.post("/api/targets/{target_id}/runs", status_code=201)
    def start_run(target_id: str, body: RunStartIn | None = None) -> dict[str, Any]:
        """Start a run. ``budget_usd`` overrides the target's budget (0 = unlimited)."""
        _require_aup()
        target = _target_or_404(target_id)
        budget = body.budget_usd if body and body.budget_usd is not None else None
        if budget is None:
            budget = float(target.get("budget_usd") or 0)
        llm = get_profile(target.get("llm_profile_id")) or llm_settings()
        if not target["model"]:
            raise HTTPException(status_code=422, detail="the target has no model")
        if not llm.get("gateway_url") and not llm.get("api_key"):
            raise HTTPException(
                status_code=422, detail=f"configure LLM profile '{llm['name']}' first"
            )
        if any(r["status"] in _ACTIVE for r in store.list_runs(target_id=target_id)):
            raise HTTPException(status_code=409, detail="this target already has a run in progress")
        source = whitebox_source(target)  # a broken folder fails here, before the run exists
        mode = body.mode if body else "strix"
        if mode == "blackboard" and os.environ.get(LEGACY_BLACKBOARD_ENV, "").strip() != "1":
            raise HTTPException(
                status_code=409,
                detail="Blackboard mode is retired for new runs; use Mission (team) instead",
            )
        source_scope = body.source_scope if body else FULL
        baseline_id = _baseline_id(target, source, mode) if source_scope == CHANGED else ""
        run = store.create_run(
            target_id,
            max_turns=max_turns_for(target["run_level"]),
            model=target["model"],
            llm_profile=llm["name"],
            budget_usd=budget,
            mode=mode,
            source_scope=source_scope,
            baseline_run_id=baseline_id,
        )
        if mode == "mission":
            # v0.9.0d: the run keeps the spawn mode it started with, also on resume.
            store.update_run(run["id"], spawn_mode=str(target.get("spawn_mode") or POOL_MODE))
            run = store.get_run(run["id"]) or run
        auth = store.get_target_auth(target_id)
        if mode == "blackboard":
            save_redactions(data / "runs" / run["id"], secret_values(auth))
            try:
                return missions.start(run, target)
            except Exception as exc:
                logger.exception("blackboard run %s could not start", run["id"])
                failed = {"status": "failed", "error": str(exc), "ended_at": now()}
                store.update_run(run["id"], **failed)
                notifier.run_changed(run, failed)
                raise HTTPException(status_code=500, detail="the run could not start") from exc
        if not in_window(target.get("test_window")):
            # Outside the target's test window: wait, start when it opens (STEP 7C-1).
            store.update_run(run["id"], status="paused", pause_reason="window")
            return store.get_run(run["id"]) or run
        try:
            _launch(run, target)
        except Exception as exc:
            failed = {"status": "failed", "error": str(exc), "ended_at": now()}
            store.update_run(run["id"], **failed)
            notifier.run_changed(run, failed)
            raise HTTPException(status_code=500, detail="the run could not start") from exc
        return store.get_run(run["id"]) or run

    def _source_baseline(target: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]] | None:
        """The newest run that a changed-files run can compare with, and its file hashes.

        Only a run that finished by itself counts: a stopped, failed or budget-cut run
        may not have looked at everything it was given.
        """
        for run in store.list_runs(target_id=target["id"]):
            if run["mode"] not in SOURCE_REVIEW_MODES or run["status"] != "completed":
                continue
            if _budget_wrapped(run["id"]) or _cut_short(run["id"]):
                continue
            files = read_manifest(data / "runs" / run["id"])
            if files is not None:
                return run, files
        return None

    def _cut_short(run_id: str) -> bool:
        """The run hit its turn or budget limit and the operator chose to finish there."""
        return any(
            d["kind"] == "extend" and d.get("answer") == FINISH_OPTION
            for d in board.decisions(run_id)
        )

    def _changes_since_baseline(
        target: dict[str, Any], source: Path | None
    ) -> tuple[dict[str, Any], Changes]:
        if source is None:
            raise HTTPException(status_code=422, detail="this target has no source code folder")
        found = _source_baseline(target)
        if found is None:
            raise HTTPException(
                status_code=409,
                detail="no completed run to compare with yet; start a full source run first",
            )
        run, files = found
        try:
            return run, compare(files, hash_files(source))
        except SourceError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    def _baseline_id(target: dict[str, Any], source: Path | None, mode: str) -> str:
        """The run that a new changed-files run compares with; refuses an empty review."""
        if mode not in SOURCE_REVIEW_MODES:
            raise HTTPException(status_code=422, detail="use Mission or Classic for this")
        run, changes = _changes_since_baseline(target, source)
        if not changes.total:
            raise HTTPException(status_code=409, detail=NO_CHANGES)
        return str(run["id"])

    @app.get("/api/targets/{target_id}/source-changes")
    def source_changes(target_id: str) -> dict[str, Any]:
        """What a changed-files run would review (reads the whole source folder)."""
        target = _target_or_404(target_id)
        try:
            run, changes = _changes_since_baseline(target, whitebox_source(target))
        except HTTPException as exc:
            return {"available": False, "reason": str(exc.detail)}
        return {
            "available": changes.total > 0,
            "reason": "" if changes.total else NO_CHANGES,
            "baseline_run_id": run["id"],
            "baseline_run_name": run.get("run_name"),
            "baseline_at": run.get("started_at"),
            **changes.counts(),
        }

    def _add_source_review(
        run: dict[str, Any], target: dict[str, Any], source: Path, spec: RunSpec
    ) -> None:
        """Save the hashes a first start works on; narrow a changed-files run to the changes."""
        wanted = run.get("source_scope") == CHANGED
        try:
            files = hash_files(source)
        except SourceError:
            if wanted:
                raise
            # Only later changed-files runs need the hashes.
            logger.warning("run %s cannot be a baseline", run["id"], exc_info=True)
            return
        goal_run = bool(RUN_LEVELS[target["run_level"]]["needs_goal"])
        spec.files[MANIFEST_FILE] = manifest_text(files, goal_run=goal_run)
        if not wanted:
            return
        baseline = store.get_run(run["baseline_run_id"])
        old = read_manifest(data / "runs" / run["baseline_run_id"])
        if baseline is None or old is None:
            raise SourceError("The run to compare with was deleted. Start a full source run.")
        findings = [
            f for f in register(runs_of(target_id=target["id"]), _ACTIVE) if not is_closed(f)
        ]
        leads = [
            e
            for e in read_coverage(find_run_dir(data / "runs" / baseline["id"]))["entries"]
            if e["open"]
        ]
        record = redact(
            change_record(compare(old, files), baseline, findings, leads),
            secret_values(store.get_target_auth(target["id"])),
        )
        spec.files[CHANGES_FILE] = json.dumps(record, indent=2, ensure_ascii=False)
        spec.files["instruction.md"] += "\n".join(scope_section(record)) + "\n"
        spec.argv += ["--workspace-file", f"{spec.workdir / CHANGES_FILE}:{SANDBOX_PATH}"]

    def _failover_env(target: dict[str, Any], model: str) -> dict[str, str]:
        """Backup LLM profiles of the target, for the engine's failover (v0.9.0h)."""
        backups = [get_profile(pid) for pid in target.get("llm_fallbacks") or []]
        return failover_env([b for b in backups if b], model)

    def _launch(run: dict[str, Any], target: dict[str, Any], note: str = "") -> None:
        """Start (or, with a run dir from an earlier start, resume) a classic/mission run.

        ``note``: an order for the root agent when a resumed run starts (v0.9.0c).
        """
        llm = get_profile(target.get("llm_profile_id")) or llm_settings()
        auth = store.get_target_auth(target["id"])
        workdir = data / "runs" / run["id"]
        run_dir = find_run_dir(workdir)
        resume = run_dir.name if run_dir is not None and (run_dir / "run.json").is_file() else None
        source = whitebox_source(target)
        spec = build_run_spec(
            target,
            run,
            llm,
            data,
            store.get_tenant(target["tenant_id"]),
            auth=auth,
            source_path=source,
            resume=resume,
            worker=run["mode"] == VERIFY_MODE,
        )
        if source is not None and not resume and run["mode"] in SOURCE_REVIEW_MODES:
            _add_source_review(run, target, source, spec)
        save_redactions(spec.workdir, secret_values(auth))
        spec.files[terms.RUN_FILE] = json.dumps(terms.run_record(store), indent=2)
        spec.env.update(skills_env(data, disabled_skills()))
        spec.env.update(search_env(api_style(llm) == "openrouter"))
        spec.env.update(_failover_env(target, run["model"]))
        if note and resume:
            spec.files[NOTE_FILE] = note
            spec.env[NOTE_ENV] = str(spec.workdir / NOTE_FILE)
        if run["mode"] == "mission":
            spec.env[BRIEF_DIR_ENV] = str(spec.workdir / BRIEF_DIR)
            missions.start_session(run, target, spec)
            if run.get("source_scope") == CHANGED:
                # Every agent of the mission reads the charter, on a resumed run too.
                text = spec.files.get(CHANGES_FILE)
                record = json.loads(text) if text else read_record(workdir)
                if record:
                    section = scope_section(record, files=40, rows=15)
                    spec.files[CHARTER_FILE] += "\n" + "\n".join(section) + "\n"
        elif run["mode"] == VERIFY_MODE:
            _verify_session(run, spec)
        handle = runner.start(spec)
        fields: dict[str, Any] = {"handle": handle, "status": "running", "pause_reason": ""}
        if not run.get("started_at"):
            fields["started_at"] = now()
        if run.get("ended_at"):
            fields.update(ended_at=None, exit_code=None, error=None)
        store.update_run(run["id"], **fields)
        if resume and run["mode"] == "mission":
            why = f"Run resumed for {ROLE_LABELS['verifier']}s." if note else "Run resumed."
            board.add_event(run["id"], actor="main", kind="resume", summary=why)

    @app.get("/api/targets/{target_id}/runs")
    def target_runs(target_id: str) -> list[dict[str, Any]]:
        return [_mask_run(r) for r in store.list_runs(target_id=target_id)]

    @app.get("/api/runs")
    def all_runs() -> list[dict[str, Any]]:
        return [_mask_run(r) for r in store.list_runs()]

    def _run_or_404(run_id: str) -> dict[str, Any]:
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        return run

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        return _mask_run(_run_or_404(run_id))

    @app.post("/api/runs/{run_id}/stop")
    def stop_run(run_id: str) -> dict[str, Any]:
        run = _run_or_404(run_id)
        if run["status"] not in _ACTIVE:
            raise HTTPException(status_code=409, detail=f"run is already {run['status']}")
        if run["status"] == "paused":
            _finish_paused(run, "stopped")
            return _mask_run(_run_or_404(run_id))
        if run["mode"] == VERIFY_MODE and not run["handle"]:
            # A Sentinel still waiting in the queue: nothing to stop.
            stopped = {"status": "stopped", "ended_at": now(), "pause_reason": ""}
            store.update_run(run_id, **stopped)
            board.set_verdict(
                str(run.get("verify_finding_id") or ""),
                "unverified",
                note="Cancelled by the operator before the Sentinel started.",
            )
            return _mask_run(_run_or_404(run_id))
        store.update_run(run_id, status="stopping")
        if run["mode"] == "blackboard":
            stopping = {**run, "status": "stopping"}
            threading.Thread(target=missions.stop, args=(stopping,), daemon=True).start()
        elif run["handle"]:
            threading.Thread(target=runner.stop, args=(run["handle"],), daemon=True).start()
        return _mask_run(_run_or_404(run_id))

    # -- delete a run (v0.9.0b): name + a sum + a final click in the UI -------------

    delete_challenges: dict[str, tuple[str, int, float]] = {}

    def _run_label(run: dict[str, Any]) -> str:
        """What the operator types to confirm: the name the Runs tab shows."""
        return str(run.get("run_name") or run["id"])

    @app.post("/api/runs/{run_id}/delete-challenge")
    def delete_challenge(run_id: str) -> dict[str, Any]:
        run = _run_or_404(run_id)
        stamp = time.monotonic()
        for key, (_, _, expires) in list(delete_challenges.items()):
            if expires < stamp:
                delete_challenges.pop(key, None)
        a, b = 2 + secrets.randbelow(18), 2 + secrets.randbelow(18)
        token = secrets.token_urlsafe(16)
        delete_challenges[token] = (run_id, a + b, stamp + DELETE_CHALLENGE_SECONDS)
        return {
            "challenge": token,
            "question": f"{a} + {b}",
            "confirm_name": _run_label(run),
            "expires_in": DELETE_CHALLENGE_SECONDS,
        }

    @app.delete("/api/runs/{run_id}", status_code=204)
    def delete_run(run_id: str, body: RunDeleteIn) -> None:
        """Delete a finished run, its Grid, its files and its Sentinel runs. Permanent."""
        run = _run_or_404(run_id)
        held = delete_challenges.pop(body.challenge, None)
        if held is None or held[0] != run_id or held[2] < time.monotonic():
            raise HTTPException(status_code=422, detail="the check expired; start again")
        if body.confirm_name.strip() != _run_label(run):
            raise HTTPException(status_code=422, detail="the name does not match")
        if body.answer.strip() != str(held[1]):
            raise HTTPException(status_code=422, detail="the answer is wrong")
        children = [
            r for r in store.list_runs(target_id=run["target_id"]) if r["parent_run_id"] == run_id
        ]
        if any(r["status"] in _ACTIVE for r in [run, *children]):
            raise HTTPException(status_code=409, detail="stop the run (and its Sentinels) first")
        parent = store.get_run(str(run.get("parent_run_id") or ""))
        if parent is not None:
            # A Sentinel run: its reports leave the parent's findings.
            kept = [f for f in parent["findings"] if not str(f.get("id")).startswith(f"{run_id}:")]
            if kept != parent["findings"]:
                store.update_run(parent["id"], findings=kept)
        for doomed in [*children, run]:
            store.delete_run(doomed["id"])
            folder = (data / "runs" / doomed["id"]).resolve()
            if folder.is_relative_to(data / "runs") and folder.is_dir():
                shutil.rmtree(folder, ignore_errors=True)
        logger.info("run %s deleted by the operator (%d Sentinel runs)", run_id, len(children))

    def _pause(run: dict[str, Any], reason: str) -> None:
        store.update_run(run["id"], status="pausing", pause_reason=reason)
        if run["handle"]:
            threading.Thread(target=runner.stop, args=(run["handle"],), daemon=True).start()
        if run["mode"] == "mission":
            board.add_event(run["id"], actor="main", kind="pause", summary=PAUSE_NOTES[reason])

    def _finish_paused(run: dict[str, Any], status: str) -> None:
        for decision in board.decisions(run["id"], status="pending"):
            board.answer_decision(decision["id"], FINISH_OPTION, by="operator")
        updates = {"status": status, "ended_at": now(), "pause_reason": ""}
        store.update_run(run["id"], **updates)
        if run["mode"] == "mission":
            missions.sync_session(run, None, status)
            _close_in_run_sentinels(run, status)
        notifier.run_changed(run, updates)

    @app.post("/api/runs/{run_id}/pause")
    def pause_run(run_id: str) -> dict[str, Any]:
        """Pause a classic/mission run: the engine stops, its session is kept for resume."""
        run = _run_or_404(run_id)
        if run["mode"] == "blackboard":
            raise HTTPException(status_code=409, detail="blackboard runs cannot be paused")
        if run["status"] != "running":
            raise HTTPException(status_code=409, detail=f"run is {run['status']}")
        _pause(run, "operator")
        return _mask_run(_run_or_404(run_id))

    @app.post("/api/runs/{run_id}/resume")
    def resume_run(run_id: str) -> dict[str, Any]:
        run = _run_or_404(run_id)
        if run["status"] != "paused":
            raise HTTPException(status_code=409, detail=f"run is {run['status']}")
        if run["pause_reason"] in ("extend", "budget"):
            raise HTTPException(status_code=409, detail="answer the open question first")
        target = _target_or_404(run["target_id"])
        window = target.get("test_window")
        if not in_window(window):
            raise HTTPException(
                status_code=409,
                detail=f"outside the test window {describe_window(window)}; "
                "the run resumes by itself when it opens",
            )
        try:
            _launch(run, target)
        except Exception as exc:
            logger.exception("run %s could not resume", run_id)
            raise HTTPException(status_code=500, detail="the run could not resume") from exc
        return _mask_run(_run_or_404(run_id))

    def masked(run_id: str, payload: Any) -> Any:
        """Mask the target's secrets (and operator answers) in run data."""
        return redact(payload, load_redactions(data / "runs" / run_id))

    @app.get("/api/runs/{run_id}/data/{kind}")
    def run_data(run_id: str, kind: str) -> Any:
        _run_or_404(run_id)
        run_dir = _run_dir_of(run_id)
        if run_dir is None:
            return {"ready": False}
        if kind == "summary":
            return masked(run_id, read_run_summary(run_dir))
        if kind == "transcript":
            return masked(run_id, build_run_state(run_dir))
        if kind == "vulnerabilities":
            return masked(run_id, read_vulnerabilities(run_dir))
        if kind == "report":
            run = _run_or_404(run_id)
            if run["mode"] == "blackboard":
                path = missions.report_path(run_id)
                text = path.read_text(encoding="utf-8") if path.is_file() else ""
                return masked(run_id, {"markdown": text})
            return masked(run_id, {"markdown": read_report_markdown(run_dir)})
        raise HTTPException(status_code=404, detail="unknown data kind")

    @app.get("/api/runs/{run_id}/findings/{finding_id}")
    def run_finding(run_id: str, finding_id: str) -> dict[str, Any]:
        run = _run_or_404(run_id)
        run_dir = find_run_dir(data / "runs" / run_id)
        if (sentinel := _sentinel_source(run, finding_id)) is not None:
            run_dir, finding_id = sentinel
        elif run["mode"] == "blackboard":
            # Blackboard findings are "<task id>:<report id>" (one report file per worker).
            task_id, _, finding_id = finding_id.partition(":")
            task = board.get_task(task_id)
            run_dir = (
                missions.worker_run_dir(run_id, task_id)
                if task and task["run_id"] == run_id
                else None
            )
        vulns = read_vulnerabilities(run_dir) if run_dir else []
        for vuln in vulns:
            if isinstance(vuln, dict) and str(vuln.get("id")) == finding_id:
                return dict(masked(run_id, vuln))
        raise HTTPException(status_code=404, detail="finding not found")

    # -- live view, agent flow, steering -------------------------------------

    def _run_dir_of(run_id: str) -> Path | None:
        """The engine run dir; for a blackboard run, its running (or latest) worker's."""
        run = store.get_run(run_id)
        if run is not None and run["mode"] == "blackboard":
            return missions.run_dir(run_id)
        return find_run_dir(data / "runs" / run_id)

    def _flow_payload(run: dict[str, Any]) -> dict[str, Any]:
        if run["mode"] == "blackboard":
            # Main -> Planner -> tasks; every worker in Live agents (7B-hf1).
            payload = build_board_flow(run, board, missions, flows)
            return {
                "run_id": run["id"],
                "run_status": run["status"],
                "active": run["status"] in _ACTIVE,
                **masked(run["id"], payload),
            }
        run_dir = _run_dir_of(run["id"])
        base = {
            "run_id": run["id"],
            "run_status": run["status"],
            "active": run["status"] in _ACTIVE,
        }
        if run_dir is None:
            return {**base, "ready": False, "nodes": [], "edges": [], "agents": [], "steering": []}
        payload = flows.get(run_dir)
        if run["mode"] == "mission":
            payload = with_mission_roles(payload)
        return {**base, "mode": run["mode"], **masked(run["id"], payload)}

    @app.get("/api/runs/{run_id}/flow")
    def run_flow(run_id: str) -> dict[str, Any]:
        return _flow_payload(_run_or_404(run_id))

    @app.get("/api/runs/{run_id}/traffic")
    def run_traffic(
        run_id: str,
        q: str = "",
        method: str = "",
        status: str = "",
        scope: str = "",
        offset: int = 0,
        limit: int = 200,
    ) -> dict[str, Any]:
        """HTTP requests the run's agents sent through the sandbox proxy (STEP 8)."""
        run = _run_or_404(run_id)
        target = _target_or_404(run["target_id"])
        result = list_traffic(
            _run_dir_of(run_id),
            target,
            q=q[:200],
            method=method[:10],
            status=status[:4],
            scope=scope[:3],
            offset=offset,
            limit=limit,
        )
        return {"run_id": run_id, "run_status": run["status"], **masked(run_id, result)}

    @app.get("/api/runs/{run_id}/traffic/{request_id}")
    def run_traffic_request(run_id: str, request_id: str) -> dict[str, Any]:
        run = _run_or_404(run_id)
        target = _target_or_404(run["target_id"])
        try:
            return dict(masked(run_id, traffic_request(_run_dir_of(run_id), target, request_id)))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="request not found") from exc

    @app.get("/api/runs/{run_id}/coverage")
    def run_coverage(run_id: str) -> dict[str, Any]:
        """What the team reviewed and how each surface closed (STEP 7D)."""
        run = _run_or_404(run_id)
        payload = read_coverage(_run_dir_of(run_id))
        return {"run_id": run_id, "run_status": run["status"], **masked(run_id, payload)}

    @app.get("/api/runs/{run_id}/wstg")
    def run_wstg_coverage(run_id: str) -> dict[str, Any]:
        """WSTG tests a run touched (finding / reviewed / not seen) and its CWEs (v0.9.0i)."""
        run = _run_or_404(run_id)
        payload = run_wstg(read_coverage(_run_dir_of(run_id)), run["findings"])
        return {"run_id": run_id, **masked(run_id, payload)}

    @app.get("/api/targets/{target_id}/compare")
    def compare_runs(target_id: str) -> dict[str, Any]:
        """Finished runs side by side: the Mission vs Classic benchmark (STEP 7D)."""
        target = _target_or_404(target_id)
        states = {k[1]: v["status"] for k, v in store.finding_states([target_id]).items()}
        proofs = {k[1] for k in evidence.summary([target_id])}
        rows = []
        for r in store.list_runs(target_id=target_id):
            if r["status"] in _ACTIVE or r["mode"] == VERIFY_MODE:
                continue
            run_dir = _run_dir_of(r["id"])
            row = compare_row(r, read_coverage(run_dir), _grid_endpoints(target, r))
            # v0.9.0i: what the run produced and what it took.
            events = board.events(r["id"]) if r["mode"] == "mission" else []
            tasks = board.tasks(r["id"]) if r["mode"] == "mission" else []
            outcome = run_outcome(
                r,
                run_dir,
                states=states,
                proofs=proofs,
                loops=sum(1 for e in events if e.get("kind") == "loop"),
                strikers=sum(1 for t in tasks if t.get("agent_id") or t.get("started_at")),
            )
            row.update(
                outcome=outcome,
                with_evidence=outcome["with_evidence"],
                cost_per_finding=outcome["cost_per_finding"],
                agents=outcome["agents"],
                tool_calls=outcome["tool_calls"],
                tool_errors=outcome["tool_errors"],
                loops_stopped=outcome["loops_stopped"],
            )
            rows.append(row)
        return {"target_id": target_id, "runs": rows}

    def _grid_endpoints(target: dict[str, Any], run: dict[str, Any]) -> list[str]:
        """In-scope endpoint paths a mission/blackboard run mapped on its Grid."""
        if run["mode"] not in ("mission", "blackboard"):
            return []
        amap = build_assets(target, board.facts(run["id"]), board.findings(run["id"]))
        return [str(ep["path"]) for host in amap["hosts"] for ep in host["endpoints"]]

    @app.get("/api/targets/{target_id}/assets")
    def target_assets(target_id: str) -> dict[str, Any]:
        """The target's scoped asset map from its mission/blackboard runs (STEP 7C-2)."""
        target = _target_or_404(target_id)
        runs = [
            r
            for r in store.list_runs(target_id=target_id)
            if r["mode"] in ("mission", "blackboard")
        ]
        facts = [f for r in runs for f in board.facts(r["id"])]
        findings = [f for r in runs for f in board.findings(r["id"])]
        payload = build_assets(target, facts, findings)
        payload["runs"] = len(runs)
        secrets_seen = sorted({v for r in runs for v in load_redactions(data / "runs" / r["id"])})
        return dict(redact(payload, secrets_seen))

    @app.get("/api/targets/{target_id}/live")
    def target_live(target_id: str, run_id: str | None = None) -> dict[str, Any]:
        _target_or_404(target_id)
        runs = store.list_runs(target_id=target_id)
        if run_id:
            run = next((r for r in runs if r["id"] == run_id), None)
            if run is None:
                raise HTTPException(status_code=404, detail="run not found")
        else:
            # An active run first, else the newest run that left data behind.
            run = next((r for r in runs if r["status"] in _ACTIVE), None) or next(
                (r for r in runs if _run_dir_of(r["id"]) is not None), None
            )
        if run is None:
            return {"run_id": None, "ready": False, "nodes": [], "edges": [], "agents": []}
        return _flow_payload(run)

    @app.get("/api/runs/{run_id}/agents/{agent_id}/events")
    def run_agent_events(run_id: str, agent_id: str, after: int = 0) -> dict[str, Any]:
        _run_or_404(run_id)
        run_dir, inner = _agent_dir(run_id, agent_id)
        if run_dir is None:
            return {"agent": None, "events": [], "truncated": False}
        result = agent_events(run_dir, inner, after=max(0, after))
        if inner != agent_id and isinstance(result.get("agent"), dict):
            result["agent"] = {**result["agent"], "id": agent_id}
        result = rename_agents(result, _display_names(run_id, run_dir))
        return dict(masked(run_id, result))

    def _display_names(run_id: str, run_dir: Path | None) -> dict[str, str]:
        """Mission runs: agent id -> display name (Nexus, Cortex 2, Sentinel ...)."""
        run = store.get_run(run_id)
        if run is None or run["mode"] != "mission" or run_dir is None:
            return {}
        payload = with_mission_roles(flows.get(run_dir))
        return {a["id"]: a["name"] for a in payload["agents"]}

    def _agent_dir(run_id: str, agent_id: str | None) -> tuple[Path | None, str]:
        """The run dir an agent lives in (a worker's for ``<task>.<agent>`` ids)."""
        parts = split_agent_id(agent_id or "")
        if parts is not None:
            task = board.get_task(parts[0])
            if task is not None and task["run_id"] == run_id:
                return missions.worker_run_dir(run_id, parts[0]), parts[1]
        return _run_dir_of(run_id), agent_id or ""

    @app.get("/api/runs/{run_id}/log")
    def run_log_view(run_id: str, after: int = 0) -> dict[str, Any]:
        """Everything the run's agents thought and did, plus the engine log tail."""
        run = _run_or_404(run_id)
        run_dir = _run_dir_of(run_id)
        base = {
            "run_id": run_id,
            "run_status": run["status"],
            "active": run["status"] in _ACTIVE,
            "error": run["error"],
            "engine_log": log_tail(
                missions.workdir(run_id) if run["mode"] == "blackboard" else data / "runs" / run_id,
                60,
            ),
        }
        if run_dir is None:
            return dict(masked(run_id, {**base, "agents": [], "events": [], "truncated": False}))
        log = rename_agents(run_log(run_dir, after=max(0, after)), _display_names(run_id, run_dir))
        return dict(masked(run_id, {**base, **log}))

    @app.get("/api/runs/{run_id}/steer")
    def list_steering(run_id: str) -> list[dict[str, Any]]:
        _run_or_404(run_id)
        run_dir = _run_dir_of(run_id)
        return list(masked(run_id, read_steering(run_dir))) if run_dir else []

    def _live_run_dir(run_id: str) -> Path:
        run = _run_or_404(run_id)
        if run["status"] not in ("running", "queued"):
            raise HTTPException(status_code=409, detail=f"run is {run['status']}")
        run_dir = _run_dir_of(run_id)
        if run_dir is None:
            raise HTTPException(status_code=409, detail="the run has not started its agents yet")
        return run_dir

    def _send(run_id: str, body: SteerIn, kind: str) -> dict[str, Any]:
        run = _run_or_404(run_id)
        if run["mode"] == "blackboard" and split_agent_id(body.agent_id or "") is None:
            return _board_message(run, body.message.strip())
        run_dir = _live_run_dir(run_id)
        agent_id = body.agent_id
        if split_agent_id(agent_id or "") is not None:
            worker_dir, agent_id = _agent_dir(run_id, agent_id)
            if worker_dir is None:
                raise HTTPException(status_code=409, detail="that worker has not started")
            run_dir = worker_dir
        message = body.message.strip()
        if not message:
            raise HTTPException(status_code=422, detail="write a message")
        item = {"kind": kind, "agent_id": agent_id, "message": message}
        prefix = "ch" if kind == "chat" else "st"
        return queue_item(run_dir, item, prefix=prefix, wait_seconds=steer_wait_seconds)

    def _board_message(run: dict[str, Any], message: str) -> dict[str, Any]:
        """Thunderline in a blackboard run talks to Main: a standing order on the board,
        copied to the workers running now so it takes effect at once."""
        if run["status"] not in _ACTIVE:
            raise HTTPException(status_code=409, detail=f"run is {run['status']}")
        if not message:
            raise HTTPException(status_code=422, detail="write a message")
        event = missions.operator_message(run, message)
        note = f"Operator instruction ({NEXUS} and {ROLE_LABELS['planner']} have it too): {message}"
        for task in board.tasks(run["id"]):
            worker_dir = (
                missions.worker_run_dir(run["id"], task["id"])
                if task["status"] == "in_progress"
                else None
            )
            if worker_dir is not None:
                with contextlib.suppress(Exception):
                    queue_item(
                        worker_dir,
                        {"kind": "steer", "agent_id": None, "message": note},
                        prefix="st",
                        wait_seconds=0,
                    )
        return {
            "id": event["id"],
            "kind": "chat",
            "agent_id": None,
            "message": message,
            "status": "delivered",
            "error": None,
            "created_at": event["created_at"],
        }

    def _board_chat(run: dict[str, Any]) -> list[dict[str, Any]]:
        """Thunderline of a blackboard run: you and Main, plus what workers asked."""
        entries: list[dict[str, Any]] = []
        for event in board.events(run["id"]):
            if event["actor"] == "operator" and event["kind"] == "instruction":
                entries.append(
                    {
                        "id": event["id"],
                        "role": "operator",
                        "kind": "chat",
                        "agent_id": None,
                        "message": event["summary"],
                        "status": "delivered",
                        "error": None,
                        "created_at": event["created_at"],
                    }
                )
            elif event["actor"] == "main" and event["kind"] in ("reply", "directive", "finish"):
                entries.append(
                    {
                        "id": event["id"],
                        "role": "agent",
                        "kind": "reply",
                        "agent_id": None,
                        "agent_name": NEXUS,
                        "reply_to": event["detail"].get("reply_to"),
                        "message": event["summary"],
                        "created_at": event["created_at"],
                    }
                )
        for task in board.tasks(run["id"]):
            worker_dir = missions.worker_run_dir(run["id"], task["id"])
            if worker_dir is None:
                continue
            for entry in read_chat(worker_dir):
                if entry["role"] != "agent":
                    continue
                aid = entry.get("agent_id")
                entries.append(
                    {
                        **entry,
                        "agent_id": f"{task['id']}.{aid}" if aid else None,
                        "agent_name": f"{ROLE_LABELS['worker']} · {task['title']}",
                    }
                )
        entries.sort(key=lambda e: str(e.get("created_at") or ""))
        return entries

    @app.post("/api/runs/{run_id}/steer", status_code=202)
    def steer(run_id: str, body: SteerIn) -> dict[str, Any]:
        return _send(run_id, body, "steer")

    # -- Thunderline: two-way chat and operator-input requests ----------------

    @app.get("/api/runs/{run_id}/chat")
    def run_chat(run_id: str) -> dict[str, Any]:
        run = _run_or_404(run_id)
        if run["mode"] == "blackboard":
            return {
                "run_id": run_id,
                "run_status": run["status"],
                "active": run["status"] in _ACTIVE,
                "ready": True,
                "messages": masked(run_id, _board_chat(run)),
            }
        run_dir = _run_dir_of(run_id)
        base = {
            "run_id": run_id,
            "run_status": run["status"],
            "active": run["status"] in _ACTIVE,
            "ready": run_dir is not None,
        }
        if run_dir is None:
            return {**base, "messages": []}
        messages = rename_agents(read_chat(run_dir), _display_names(run_id, run_dir))
        return {**base, "messages": masked(run_id, messages)}

    @app.post("/api/runs/{run_id}/chat", status_code=202)
    def chat(run_id: str, body: ChatIn) -> dict[str, Any]:
        return _send(run_id, body, "chat")

    def _request_dirs(run: dict[str, Any]) -> list[Path]:
        """Run dirs whose agents may be waiting on the operator (every live worker)."""
        if run["mode"] != "blackboard":
            run_dir = _run_dir_of(run["id"])
            return [run_dir] if run_dir else []
        dirs = [
            missions.worker_run_dir(run["id"], t["id"])
            for t in board.tasks(run["id"])
            if t["status"] == "in_progress"
        ]
        return [d for d in dirs if d is not None]

    def _decision_request(decision: dict[str, Any]) -> dict[str, Any]:
        """A Main question shaped like an agent's input request (same popup)."""
        expires = datetime.fromisoformat(str(decision["expires_at"]))
        created = datetime.fromisoformat(str(decision["created_at"]))
        left = max(0, int((expires - datetime.now(UTC)).total_seconds()))
        return {
            "id": decision["id"],
            "agent_id": None,
            "agent_name": "Senko" if decision["kind"] == "budget" else NEXUS,
            "question": decision["question"],
            "kind": "decision",
            "options": decision["options"],
            "default_option": decision["default_option"],
            "status": decision["status"],
            "created_at": decision["created_at"],
            "expires_at": decision["expires_at"],
            "timeout_seconds": max(int((expires - created).total_seconds()), 1),
            "seconds_left": left,
            "decision_kind": decision["kind"],
            "custom_amount": bool(decision["detail"].get("custom_amount")),
        }

    @app.get("/api/requests")
    def open_requests() -> list[dict[str, Any]]:
        """Pending operator-input requests and Main questions of every active run."""
        out: list[dict[str, Any]] = []
        for run in store.list_runs():
            if run["status"] not in _ACTIVE:
                continue
            items: list[dict[str, Any]] = []
            for run_dir in _request_dirs(run):
                names = _display_names(run["id"], run_dir)
                items.extend(
                    masked(run["id"], rename_agents(item, names))
                    for item in pending_requests(run_dir)
                )
            if run["mode"] in ("blackboard", "mission", "strix"):
                items.extend(
                    _decision_request(d) for d in board.decisions(run["id"], status="pending")
                )
            if not items:
                continue
            target = store.get_target(run["target_id"]) or {}
            tenant = store.get_tenant(target.get("tenant_id") or "") or {}
            out.extend(
                {
                    **item,
                    "run_id": run["id"],
                    "target_id": run["target_id"],
                    "target_name": target.get("name"),
                    "tenant_name": tenant.get("name"),
                }
                for item in items
            )
        return out

    def _answer_decision(run_id: str, decision_id: str, value: str) -> dict[str, Any]:
        run = _run_or_404(run_id)
        decision = board.get_decision(decision_id)
        if decision is None or decision["run_id"] != run_id:
            raise HTTPException(status_code=404, detail="question not found")
        match = ADD_PATTERN.match(value) if decision["kind"] == "budget" else None
        if match is not None and not 0 < float(match.group(1)) <= BUDGET_MAX_ADD:
            raise HTTPException(status_code=422, detail="the amount must be above $0")
        if value not in decision["options"] and match is None:
            raise HTTPException(status_code=422, detail="pick one of the options")
        if run["status"] not in _ACTIVE or not board.answer_decision(
            decision_id, value, by="operator"
        ):
            return {
                "id": decision_id,
                "request_id": decision_id,
                "status": "rejected",
                "error": f"the question is no longer open ({decision['status']})",
            }
        board.add_event(
            run_id,
            actor="operator",
            kind="answer",
            summary=f"Operator: {value}",
            detail={"decision_id": decision_id},
        )
        return {"id": decision_id, "request_id": decision_id, "status": "delivered", "error": None}

    @app.post("/api/runs/{run_id}/requests/{request_id}/answer", status_code=202)
    def answer_request(run_id: str, request_id: str, body: AnswerIn) -> dict[str, Any]:
        if request_id.startswith("dec_"):
            return _answer_decision(run_id, request_id, body.value.strip())
        run = _run_or_404(run_id)
        if run["status"] not in ("running", "queued"):
            raise HTTPException(status_code=409, detail=f"run is {run['status']}")
        run_dir, request = None, None
        for candidate in _request_dirs(run):
            request = next((r for r in read_requests(candidate) if r.get("id") == request_id), None)
            if request is not None:
                run_dir = candidate
                break
        if request is None or run_dir is None:
            raise HTTPException(status_code=404, detail="request not found")
        if request.get("status") != "pending":
            raise HTTPException(status_code=409, detail=f"the request is {request['status']}")
        value = body.value.strip()
        if not value:
            raise HTTPException(status_code=422, detail="type the answer")
        # Mask the answer in everything served later (it lands in the transcript).
        save_redactions(data / "runs" / run_id, [value])
        result = queue_item(
            run_dir,
            {"kind": "answer", "request_id": request_id, "value": value},
            prefix="an",
            wait_seconds=steer_wait_seconds,
        )
        return {
            "id": result.get("id"),
            "request_id": request_id,
            "status": result.get("status"),
            "error": result.get("error"),
        }

    # -- Blackboard (blackboard-mode runs) -------------------------------------

    def _board_run(run_id: str, *, read: bool = False) -> dict[str, Any]:
        """A blackboard run; ``read``: a mission run's board too (facts, leads, search)."""
        run = _run_or_404(run_id)
        if run["mode"] != "blackboard" and not (read and run["mode"] == "mission"):
            raise HTTPException(status_code=409, detail="this run is not in blackboard mode")
        return run

    @app.get("/api/runs/{run_id}/board")
    def run_board(run_id: str) -> dict[str, Any]:
        run = _board_run(run_id, read=True)
        snap = board.snapshot(run_id)
        snap["mode"] = run["mode"]
        snap["current_task_id"] = (missions.current_task(run_id) or {}).get("id")
        snap["run_status"] = run["status"]
        snap["active"] = run["status"] in _ACTIVE
        # On-demand Sentinels: each finding's verify run and whether it can get one.
        runs = {r["id"]: r for r in store.list_runs(target_id=run["target_id"])}
        for finding in snap["findings"]:
            child = runs.get(str(finding.get("verify_run_id") or ""))
            finding.update(_sentinel_info(finding, child))
        snap["spawn_mode"] = run.get("spawn_mode") or ""
        session = missions.session_task(run_id) if run["mode"] == "mission" else None
        if run.get("spawn_mode") == POOL_MODE and session is not None:
            snap["queue"] = pool.snapshot(run_id, session["id"], slots=_pool_slots(run))
        snap["hypotheses"] = board.hypotheses(run_id)  # v0.9.0g
        return dict(masked(run_id, snap))

    def _queue_run(run_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        run = _board_run(run_id, read=True)
        session = missions.session_task(run_id)
        if run.get("spawn_mode") != POOL_MODE or session is None:
            raise HTTPException(status_code=409, detail="this run has no Striker queue")
        return run, session

    def _queue_task(run_id: str, session: dict[str, Any], task_id: str) -> dict[str, Any]:
        task = board.get_task(task_id)
        if task is None or task["run_id"] != run_id or not is_pool_task(task, session["id"]):
            raise HTTPException(status_code=404, detail="task not found")
        return task

    @app.post("/api/runs/{run_id}/queue", status_code=201)
    def add_queue_task(run_id: str, body: QueueTaskIn) -> dict[str, Any]:
        """The operator adds a task to a mission's Striker queue (v0.9.0d)."""
        run, session = _queue_run(run_id)
        if run["status"] not in _ACTIVE:
            raise HTTPException(status_code=409, detail=f"run is {run['status']}")
        target = store.get_target(run["target_id"]) or {}
        result = pool.queue(
            run_id,
            session["id"],
            [body.model_dump()],
            created_by="operator",
            striker_turns=int(target.get("striker_turns") or 60),
            limit=1,
        )
        if not result["accepted"]:
            reason = result["rejected"][0]["reason"] if result["rejected"] else "not queued"
            raise HTTPException(status_code=422, detail=reason)
        board.add_event(
            run_id,
            actor="operator",
            kind="queue",
            summary=f"Operator queued: {body.title}",
            detail=result,
        )
        accepted: dict[str, Any] = result["accepted"][0]
        return accepted

    @app.post("/api/runs/{run_id}/queue/{task_id}/cancel")
    def cancel_queue_task(run_id: str, task_id: str) -> dict[str, Any]:
        run, session = _queue_run(run_id)
        task = _queue_task(run_id, session, task_id)
        if not pool.cancel(run_id, session["id"], [task_id], "by the operator"):
            raise HTTPException(status_code=409, detail=f"task is {task['status']}")
        board.add_event(
            run["id"],
            actor="operator",
            kind="cancel",
            summary=f"Operator cancelled: {task['title']}",
            detail={"task_ids": [task_id]},
        )
        return board.get_task(task_id) or task

    @app.put("/api/runs/{run_id}/queue/{task_id}/priority")
    def queue_priority(run_id: str, task_id: str, body: QueuePriorityIn) -> dict[str, Any]:
        _, session = _queue_run(run_id)
        task = _queue_task(run_id, session, task_id)
        if task["status"] != "pending":
            raise HTTPException(status_code=409, detail=f"task is {task['status']}")
        pool.set_priority(task_id, body.priority)
        return board.get_task(task_id) or task

    def _sentinel_info(finding: dict[str, Any], child: dict[str, Any] | None) -> dict[str, Any]:
        """A Grid finding's Sentinel: its run, whether it is busy, whether it can get one.

        Since v0.9.0c a mission run's Sentinel works inside the run itself
        (``in_run``): it is busy while the run is active and no verdict came yet.
        """
        in_run = child is not None and child["id"] == finding["run_id"]
        busy = child is not None and child["status"] in _ACTIVE
        if in_run and finding.get("verdict"):
            busy = False
        return {
            "verdict": finding.get("verdict") or "",
            "verifiable": finding["status"] in VERIFIABLE and not busy,
            "verify_run": (
                {
                    "id": child["id"],
                    "status": child["status"] if busy or not in_run else "completed",
                    "pause_reason": child.get("pause_reason") or "",
                    "cost_usd": None if in_run else child.get("cost_usd"),
                    "budget_usd": None if in_run else child.get("budget_usd"),
                    "in_run": in_run,
                }
                if child
                else None
            ),
        }

    @app.post("/api/runs/{run_id}/board/import")
    async def import_scan_file(run_id: str, request: Request) -> dict[str, Any]:
        """Operator: put an nmap / nuclei / httpx / ffuf output on the Grid (v0.9.0g, no LLM)."""
        run = _board_run(run_id, read=True)
        form = await request.form(max_files=1, max_fields=4)
        upload = form.get("file")
        if upload is None or isinstance(upload, str):
            raise HTTPException(status_code=422, detail="Choose a scan output file.")
        raw = await upload.read(SCAN_MAX_BYTES + 1)
        if len(raw) > SCAN_MAX_BYTES:
            raise HTTPException(status_code=413, detail="the file is larger than 8 MB")
        kind = str(form.get("kind") or "auto")
        parsed = await asyncio.to_thread(parse_scan, raw.decode("utf-8", errors="replace"), kind)
        if "error" in parsed:
            raise HTTPException(status_code=422, detail=parsed["error"])
        added = sum(
            0
            if board.add_fact(
                run["id"], None, kind=f["kind"], value=f["value"], detail=f.get("detail")
            ).get("duplicate")
            else 1
            for f in parsed["facts"]
        )
        for lead in parsed["leads"]:
            board.add_finding(
                run["id"],
                None,
                title=lead["title"],
                endpoint=lead.get("endpoint"),
                severity=lead.get("severity") or "info",
                cwe=lead.get("vuln_class"),
                summary=lead.get("summary"),
            )
        board.add_event(
            run["id"],
            actor="operator",
            kind="import",
            summary=f"Imported {parsed['kind']}: {added} new facts, {len(parsed['leads'])} leads",
        )
        return {"kind": parsed["kind"], "facts": added, "leads": len(parsed["leads"])}

    @app.post("/api/runs/{run_id}/board/tasks", status_code=201)
    def add_board_task(run_id: str, body: BoardTaskIn) -> dict[str, Any]:
        run = _board_run(run_id)
        if run["status"] != "running":
            raise HTTPException(status_code=409, detail=f"run is {run['status']}")
        known = {t["id"] for t in board.tasks(run_id)}
        unknown = [p for p in body.prerequisites if p not in known]
        if unknown:
            raise HTTPException(status_code=422, detail=f"unknown prerequisite {unknown[0]}")
        planned = PlannedTask(
            title=body.title.strip(),
            objective=body.objective.strip(),
            role=body.role,
            prerequisites=tuple(body.prerequisites),
            priority=body.priority,
        )
        task = missions.add_operator_task(run, planned)
        missions.dispatch(run)
        return board.get_task(task["id"]) or task

    @app.post("/api/runs/{run_id}/board/tasks/{task_id}/cancel")
    def cancel_board_task(run_id: str, task_id: str) -> dict[str, Any]:
        _board_run(run_id)
        task = board.get_task(task_id)
        if task is None or task["run_id"] != run_id:
            raise HTTPException(status_code=404, detail="task not found")
        if task["status"] == "pending":
            board.update_task(task_id, status="cancelled", note="cancelled by the operator")
        elif task["status"] == "in_progress" and task.get("handle"):
            threading.Thread(target=runner.stop, args=(task["handle"],), daemon=True).start()
        else:
            raise HTTPException(status_code=409, detail=f"task is {task['status']}")
        return board.get_task(task_id) or task

    @app.get("/api/runs/{run_id}/board/search")
    def search_board(run_id: str, q: str = "") -> dict[str, Any]:
        _board_run(run_id, read=True)
        return dict(
            masked(
                run_id,
                {"logs": board.search([run_id], q), **board.search_board([run_id], q)},
            )
        )

    @app.get("/api/runs/{run_id}/board/artifacts/{artifact_id}")
    def board_artifact(run_id: str, artifact_id: str, tail: int = 200_000) -> dict[str, Any]:
        _board_run(run_id)
        art = board.get_artifact(artifact_id)
        if art is None or art["run_id"] != run_id:
            raise HTTPException(status_code=404, detail="artifact not found")
        path = (data / art["path"]).resolve()
        if not path.is_relative_to(data):
            raise HTTPException(status_code=404, detail="artifact not found")
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        limit = max(1000, min(tail, 1_000_000))
        art["truncated"] = len(text) > limit
        art["content"] = text[-limit:]
        return dict(masked(run_id, art))

    def _sentinel_in_run(
        run: dict[str, Any],
        target: dict[str, Any],
        finding: dict[str, Any],
        body: VerifyIn | None,
    ) -> dict[str, Any]:
        """v0.9.0c: Nexus sends the Sentinel inside the original mission run.

        A running run gets the order through Thunderline's inbox; a paused one gets it
        when it resumes; an ended one is resumed (its agents come back from their saved
        sessions) with the order. No new run appears on the Runs tab.
        """
        if finding.get("verify_run_id") == run["id"] and not finding.get("verdict"):
            raise HTTPException(status_code=409, detail="a Sentinel is already on this finding")
        workdir = data / "runs" / run["id"]
        run_dir = find_run_dir(workdir)
        if run_dir is None or not (runtime_state_dir(run_dir) / "agents.json").is_file():
            raise HTTPException(
                status_code=409, detail="the run's agent files are gone, so it cannot continue"
            )
        ended = run["status"] not in _ACTIVE
        if run["status"] in ("queued", "pausing", "stopping"):
            raise HTTPException(status_code=409, detail=f"the run is {run['status']}; try again")
        if ended:
            busy = [
                r
                for r in store.list_runs(target_id=target["id"])
                if r["id"] != run["id"] and r["status"] in _ACTIVE
            ]
            if busy:
                raise HTTPException(
                    status_code=409,
                    detail="another run is busy on this target; verify when it ends",
                )
            window = target.get("test_window")
            if not in_window(window):
                raise HTTPException(
                    status_code=409,
                    detail=f"outside the test window {describe_window(window)}",
                )
            llm = get_profile(target.get("llm_profile_id")) or llm_settings()
            if not llm.get("gateway_url") and not llm.get("api_key"):
                raise HTTPException(
                    status_code=422, detail=f"configure LLM profile '{llm['name']}' first"
                )
        briefs = workdir / BRIEF_DIR
        briefs.mkdir(parents=True, exist_ok=True)
        (briefs / f"{finding['id']}.md").write_text(
            build_brief(board, run, finding, [run_dir], in_run=True), encoding="utf-8"
        )
        order = nexus_order([finding])
        board.mark_verifying(finding["id"], run["id"])
        board.add_event(
            run["id"],
            actor="operator",
            kind="verify",
            summary=f"Asked {NEXUS} for a {ROLE_LABELS['verifier']}: {finding['title']}",
            detail={"finding_id": finding["id"], "in_run": True},
        )
        if not ended:
            queue_item(
                run_dir,
                {"kind": "steer", "agent_id": None, "message": order},
                prefix="st",
                wait_seconds=0,
            )
            return store.get_run(run["id"]) or run
        budget = float(run.get("budget_usd") or 0)
        if budget > 0:
            extra = body.budget_usd if body and body.budget_usd is not None else None
            extra = extra if extra and extra > 0 else max(budget * 0.2, 1.0)
            spent = float(run.get("cost_usd") or 0)
            store.update_run(run["id"], budget_usd=round(max(budget, spent) + extra, 2))
        try:
            _launch(store.get_run(run["id"]) or run, target, note=order)
        except Exception as exc:
            logger.exception("run %s could not resume for a Sentinel", run["id"])
            board.set_verdict(finding["id"], "unverified", note="The run could not resume.")
            raise HTTPException(status_code=500, detail="the run could not resume") from exc
        return store.get_run(run["id"]) or run

    @app.post("/api/runs/{run_id}/board/findings/{finding_id}/verify", status_code=201)
    def verify_board_finding(
        run_id: str, finding_id: str, body: VerifyIn | None = None
    ) -> dict[str, Any]:
        """Send a Sentinel to verify one Grid finding, also after the mission ended.

        It runs as its own small run (mode ``verify``) on the same target, with the
        target's scope guard, test window and (unless given) budget. It waits while
        another run is busy on the target; Sentinels go one at a time.
        """
        _require_aup()
        parent = _board_run(run_id, read=True)
        finding = board.get_finding(finding_id)
        if finding is None or finding["run_id"] != run_id:
            raise HTTPException(status_code=404, detail="finding not found")
        if finding["status"] not in VERIFIABLE:
            raise HTTPException(
                status_code=409, detail=f"the finding is already {finding['status']}"
            )
        target = _target_or_404(parent["target_id"])
        if parent["mode"] == "mission":
            return _sentinel_in_run(parent, target, finding, body)
        siblings = store.list_runs(target_id=target["id"])
        if any(
            r["mode"] == VERIFY_MODE
            and r["verify_finding_id"] == finding_id
            and r["status"] in _ACTIVE
            for r in siblings
        ):
            raise HTTPException(status_code=409, detail="a Sentinel is already on this finding")
        llm = get_profile(target.get("llm_profile_id")) or llm_settings()
        if not target["model"]:
            raise HTTPException(status_code=422, detail="the target has no model")
        if not llm.get("gateway_url") and not llm.get("api_key"):
            raise HTTPException(
                status_code=422, detail=f"configure LLM profile '{llm['name']}' first"
            )
        whitebox_source(target)
        budget = body.budget_usd if body and body.budget_usd is not None else None
        if budget is None:
            budget = float(target.get("budget_usd") or 0)
        run = store.create_run(
            target["id"],
            max_turns=VERIFY_TURNS,
            model=target["model"],
            llm_profile=llm["name"],
            budget_usd=budget,
            mode=VERIFY_MODE,
            parent_run_id=run_id,
            verify_finding_id=finding_id,
        )
        store.update_run(run["id"], pause_reason=QUEUE_REASON)
        board.mark_verifying(finding_id, run["id"])
        board.add_event(
            run_id,
            actor="operator",
            kind="verify",
            summary=f"Sent a {ROLE_LABELS['verifier']} to verify: {finding['title']}",
            detail={"finding_id": finding_id, "verify_run_id": run["id"]},
        )
        try:
            _start_queued_verify(store.get_run(run["id"]) or run)
        except Exception:
            logger.exception("verify run %s could not start yet", run["id"])
        return store.get_run(run["id"]) or run

    # Worker endpoints: called by the engine in worker mode (strix/tools/blackboard),
    # authorised by the task's token, which exists only while the task runs.

    def _worker_task(
        task_id: str, token: str | None, pool_task: str | None = None
    ) -> dict[str, Any]:
        task = board.task_for_token(task_id, token or "")
        if task is None or task["status"] != "in_progress":
            raise HTTPException(status_code=403, detail="not this task's worker")
        if pool_task:
            # A pool Striker's writes belong to its Grid task (v0.9.0d).
            child = board.get_task(pool_task)
            if child is not None and is_pool_task(child, task["id"]):
                return child
        return task

    # Striker pool (v0.9.0d): the engine's dispatcher and Cortex's queue tools.

    def _pool_session(task_id: str, token: str | None) -> tuple[dict[str, Any], dict[str, Any]]:
        session = _worker_task(task_id, token)
        run = store.get_run(session["run_id"])
        if run is None or run["mode"] != "mission" or session.get("parent_id"):
            raise HTTPException(status_code=409, detail="not a mission session")
        return run, session

    def _pool_slots(run: dict[str, Any]) -> int:
        target = store.get_target(run["target_id"]) or {}
        return int(target.get("max_workers") or 3)

    @app.get("/api/worker/{task_id}/pool")
    def worker_pool(
        task_id: str, x_senko_worker_token: str | None = Header(default=None)
    ) -> dict[str, Any]:
        run, session = _pool_session(task_id, x_senko_worker_token)
        snap = pool.snapshot(run["id"], session["id"], slots=_pool_slots(run))
        snap["hypotheses_open"] = sum(
            1 for h in board.hypotheses(run["id"]) if h["status"] == "open"
        )
        return {"success": True, **snap}

    @app.post("/api/worker/{task_id}/pool/queue")
    def worker_pool_queue(
        task_id: str, body: PoolQueueIn, x_senko_worker_token: str | None = Header(default=None)
    ) -> dict[str, Any]:
        run, session = _pool_session(task_id, x_senko_worker_token)
        target = store.get_target(run["target_id"]) or {}
        result = pool.queue(
            run["id"],
            session["id"],
            body.tasks,
            striker_turns=int(target.get("striker_turns") or 60),
        )
        if result["accepted"]:
            titles = "; ".join(a["title"] for a in result["accepted"])
            board.add_event(
                run["id"],
                actor="planner",
                kind="queue",
                summary=f"Queued {len(result['accepted'])}: {titles}",
                detail=result,
            )
        return result

    @app.post("/api/worker/{task_id}/pool/cancel")
    def worker_pool_cancel(
        task_id: str, body: PoolCancelIn, x_senko_worker_token: str | None = Header(default=None)
    ) -> dict[str, Any]:
        run, session = _pool_session(task_id, x_senko_worker_token)
        done = pool.cancel(run["id"], session["id"], body.task_ids, body.reason)
        if done:
            board.add_event(
                run["id"],
                actor="planner",
                kind="cancel",
                summary=f"Cancelled {len(done)} task(s): {body.reason}".rstrip(": "),
                detail={"task_ids": done},
            )
        return {"success": True, "cancelled": done}

    @app.post("/api/worker/{task_id}/pool/claim")
    def worker_pool_claim(
        task_id: str, x_senko_worker_token: str | None = Header(default=None)
    ) -> dict[str, Any]:
        run, session = _pool_session(task_id, x_senko_worker_token)
        if run["status"] != "running":
            return {"success": True, "task": None, "why": f"the run is {run['status']}"}
        budget = float(run.get("budget_usd") or 0)
        if budget > 0 and float(run.get("cost_usd") or 0) >= budget * 0.9:
            return {"success": True, "task": None, "why": "the budget is nearly spent"}
        task = pool.claim(run["id"], session["id"])
        if task is None:
            return {"success": True, "task": None}
        brief = queue_brief(board, run, task, main_guidance(board, run["id"]))
        return {"success": True, "task": task, "brief": str(masked(run["id"], brief))}

    @app.post("/api/worker/{task_id}/pool/heartbeat")
    def worker_pool_heartbeat(
        task_id: str, body: PoolHeartbeatIn, x_senko_worker_token: str | None = Header(default=None)
    ) -> dict[str, Any]:
        run, session = _pool_session(task_id, x_senko_worker_token)
        return {"success": True, "stop": pool.heartbeat(run["id"], session["id"], body.items)}

    @app.post("/api/worker/{task_id}/pool/{pool_task}/relay")
    def worker_pool_relay(
        task_id: str,
        pool_task: str,
        body: PoolRelayIn,
        x_senko_worker_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        run, session = _pool_session(task_id, x_senko_worker_token)
        result = pool.relay(run["id"], session["id"], pool_task, body.model_dump())
        if result.get("success") and body.loop:
            _ask_loop(run, pool_task, body.blocker or body.summary)
        if result.get("success"):
            threading.Thread(
                target=_index_striker, args=(run["id"], pool_task), daemon=True
            ).start()
        return result

    # Hypothesis ledger (v0.9.0g): what Cortex believes, and what closed it.

    @app.get("/api/worker/{task_id}/hypotheses")
    def worker_hypotheses(
        task_id: str, x_senko_worker_token: str | None = Header(default=None)
    ) -> dict[str, Any]:
        run, _session = _pool_session(task_id, x_senko_worker_token)
        return {"hypotheses": board.hypotheses(run["id"])}

    @app.post("/api/worker/{task_id}/hypotheses")
    def worker_add_hypotheses(
        task_id: str, body: HypothesesIn, x_senko_worker_token: str | None = Header(default=None)
    ) -> dict[str, Any]:
        run, _session = _pool_session(task_id, x_senko_worker_token)
        result = board.add_hypotheses(run["id"], body.items, created_by="planner")
        if result["added"]:
            board.add_event(
                run["id"],
                actor="planner",
                kind="hypothesis",
                summary="Hypotheses: " + "; ".join(h["title"] for h in result["added"]),
                detail=result,
            )
        return {"success": True, **result}

    @app.post("/api/worker/{task_id}/hypotheses/{hypothesis_id}/close")
    def worker_close_hypothesis(
        task_id: str,
        hypothesis_id: str,
        body: HypothesisCloseIn,
        x_senko_worker_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        run, _session = _pool_session(task_id, x_senko_worker_token)
        hyp = board.get_hypothesis(hypothesis_id)
        if hyp is None or hyp["run_id"] != run["id"]:
            raise HTTPException(status_code=404, detail="hypothesis not found")
        try:
            closed = board.close_hypothesis(hypothesis_id, body.status, body.reason)
        except ValueError as exc:
            return {"success": False, "error": str(exc)}
        board.add_event(
            run["id"],
            actor="planner",
            kind="hypothesis",
            summary=f"{hyp['title']}: {body.status} ({_clip_line(body.reason, 160)})",
            detail={"hypothesis_id": hypothesis_id},
        )
        return {"success": True, "hypothesis": closed}

    def _index_striker(run_id: str, task_id: str) -> None:
        """A pool Striker finished: index its transcript so others can search it (v0.9.0g)."""
        try:
            task = board.get_task(task_id)
            run_dir = find_run_dir(data / "runs" / run_id)
            if task is None or run_dir is None or not task.get("agent_id"):
                return
            if any(a.get("task_id") == task_id for a in board.artifacts(run_id)):
                return
            text = transcript_text(run_dir, agent_id=str(task["agent_id"]))
            if not text:
                return
            folder = data / "runs" / run_id / "strikers"
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / f"{task_id}.txt"
            path.write_text(text, encoding="utf-8")
            board.add_artifact(
                run_id,
                task_id,
                kind="transcript",
                title=f"Transcript: {task['title']}",
                path=str(path.relative_to(data)),
                content=text,
                size=len(text.encode("utf-8")),
            )
        except Exception:
            logger.exception("could not index the transcript of %s", task_id)

    @app.post("/api/worker/{task_id}/pool/{pool_task}/release")
    def worker_pool_release(
        task_id: str,
        pool_task: str,
        body: PoolReleaseIn,
        x_senko_worker_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        run, session = _pool_session(task_id, x_senko_worker_token)
        return pool.release(
            run["id"], session["id"], pool_task, body.reason, provider_error=body.provider_error
        )

    def _ask_loop(run: dict[str, Any], task_id: str, why: str) -> None:
        """A Striker was stopped by the loop guard: the operator decides (popup)."""
        task = board.get_task(task_id)
        if task is None:
            return
        board.add_decision(
            run["id"],
            kind="loop",
            question=(
                f"A {ROLE_LABELS['worker']} kept repeating itself on '{task['title']}' and was "
                f"stopped ({_clip_line(why, 200)}). Requeue the task or leave it blocked?"
            ),
            options=[REQUEUE_OPTION, LEAVE_OPTION],
            default_option=LEAVE_OPTION,
            timeout_seconds=LOOP_DECISION_SECONDS,
            detail={"task_id": task_id},
        )
        board.add_event(
            run["id"],
            actor="worker",
            kind="loop",
            summary=f"Loop guard stopped '{task['title']}': {_clip_line(why, 300)}",
            detail={"task_id": task_id},
        )

    def _pool_sync(run: dict[str, Any], status: str | None) -> None:
        """Poll loop: stale claims back to the queue, loop answers, close at the end."""
        session = missions.session_task(run["id"])
        if session is None:
            return
        for asked in board.decisions(run["id"]):
            if asked["kind"] != "loop" or asked.get("handled"):
                continue
            decision = asked
            if asked["status"] == "pending":
                expires = datetime.fromisoformat(str(asked["expires_at"]))
                if expires > datetime.now(UTC) and status is None:
                    continue
                board.answer_decision(asked["id"], asked["default_option"], by="timeout")
                decision = board.get_decision(asked["id"]) or asked
            if decision["status"] not in ("answered", "timeout"):
                continue
            board.mark_handled(decision["id"])
            task = board.get_task(str(decision["detail"].get("task_id") or ""))
            if (
                decision.get("answer") == REQUEUE_OPTION
                and task is not None
                and task["status"] == "blocked"
                and status is None
            ):
                board.update_task(
                    task["id"],
                    status="pending",
                    attempts=0,
                    agent_id="",
                    ended_at=None,
                    note="requeued by the operator after the loop guard stopped it",
                )
        if status is None:
            pool.sweep(run["id"], session["id"])
        else:
            pool.close(run["id"], session["id"], f"the run {status}")

    @app.post("/api/worker/{task_id}/facts")
    def worker_facts(
        task_id: str,
        body: WorkerFactsIn,
        x_senko_worker_token: str | None = Header(default=None),
        x_senko_pool_task: str | None = Header(default=None),
    ) -> dict[str, Any]:
        task = _worker_task(task_id, x_senko_worker_token, x_senko_pool_task)
        return apply_worker_write(board, task, "facts", body.model_dump())

    @app.post("/api/worker/{task_id}/findings")
    def worker_lead(
        task_id: str,
        body: WorkerLeadIn,
        x_senko_worker_token: str | None = Header(default=None),
        x_senko_pool_task: str | None = Header(default=None),
    ) -> dict[str, Any]:
        task = _worker_task(task_id, x_senko_worker_token, x_senko_pool_task)
        return apply_worker_write(board, task, "findings", body.model_dump())

    @app.post("/api/worker/{task_id}/handoff")
    def worker_handoff(
        task_id: str,
        body: WorkerHandoffIn,
        x_senko_worker_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        task = _worker_task(task_id, x_senko_worker_token)
        return apply_worker_write(board, task, "handoff", body.model_dump())

    @app.post("/api/worker/{task_id}/retest")
    def worker_retest(
        task_id: str,
        body: WorkerRetestIn,
        x_senko_worker_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """A retest Sentinel's result (v0.9.0h): the finding's status, the task's Relay."""
        task = _worker_task(task_id, x_senko_worker_token)
        note = str(task.get("note") or "")
        run = store.get_run(str(task.get("handle") or ""))
        if not note.startswith(RETEST_PREFIX) or run is None:
            return {"success": False, "error": "this task is not a retest"}
        key = note[len(RETEST_PREFIX) :]
        tried = [*body.variants_tried]
        summary = body.summary.strip() or body.outcome.replace("_", " ")
        state = _set_retest_state(
            run["target_id"], key, body.outcome, _clip_line(summary, 600), run["id"]
        )
        board.write_handoff(
            task,
            status="done" if body.outcome != "inconclusive" else "partial",
            summary=f"Retest: {body.outcome.replace('_', ' ')}. {summary}",
            tried=tried,
            next_steps=[] if body.outcome != "inconclusive" else ["Retest again"],
            source="worker",
        )
        board.add_event(
            task["run_id"],
            actor="verifier",
            kind="retest",
            summary=_clip_line(f"Retest {task['title'][8:]}: {body.outcome}", 200),
            detail={"fkey": key, "retest_run_id": run["id"], "status": state["status"]},
        )
        return {"success": True, "status": state["status"]}

    @app.post("/api/targets/{target_id}/findings/{fkey}/retest", status_code=201)
    def retest_finding(target_id: str, fkey: str, body: VerifyIn | None = None) -> dict[str, Any]:
        """Send a Sentinel to retest one finding after a fix (v0.9.0h).

        A small run (mode ``verify``, ``verify_finding_id`` = ``retest:<key>``) that waits
        while another run is busy on the target, like an on-demand Sentinel. Its result
        sets the finding's status: still present -> open, fixed -> fixed, inconclusive ->
        stays retest; its requests become the finding's new evidence.
        """
        _require_aup()
        target = _target_or_404(target_id)
        row = _register_row(target_id, fkey)
        if row is None:
            raise HTTPException(status_code=404, detail="finding not found")
        if any(
            r["mode"] == VERIFY_MODE
            and r["verify_finding_id"] == f"{RETEST_PREFIX}{fkey}"
            and r["status"] in _ACTIVE
            for r in store.list_runs(target_id=target_id)
        ):
            raise HTTPException(status_code=409, detail="a retest is already running")
        llm = get_profile(target.get("llm_profile_id")) or llm_settings()
        if not target["model"]:
            raise HTTPException(status_code=422, detail="the target has no model")
        if not llm.get("gateway_url") and not llm.get("api_key"):
            raise HTTPException(
                status_code=422, detail=f"configure LLM profile '{llm['name']}' first"
            )
        whitebox_source(target)
        budget = body.budget_usd if body and body.budget_usd is not None else None
        if budget is None:
            budget = float(target.get("budget_usd") or 0)
        run = store.create_run(
            target_id,
            max_turns=VERIFY_TURNS,
            model=target["model"],
            llm_profile=llm["name"],
            budget_usd=budget,
            mode=VERIFY_MODE,
            parent_run_id=str(row["run_id"]),
            verify_finding_id=f"{RETEST_PREFIX}{fkey}",
        )
        store.update_run(run["id"], pause_reason=QUEUE_REASON)
        store.set_finding_state(
            target_id, fkey, "retest", f"Retest run {run['id']} queued by the operator."
        )
        try:
            _start_queued_verify(store.get_run(run["id"]) or run)
        except Exception:
            logger.exception("retest run %s could not start yet", run["id"])
        return _mask_run(store.get_run(run["id"]) or run)

    @app.post("/api/worker/{task_id}/verify")
    def worker_verify(
        task_id: str,
        body: WorkerVerifyIn,
        x_senko_worker_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        task = _worker_task(task_id, x_senko_worker_token)
        return apply_worker_write(board, task, "verify", body.model_dump())

    @app.get("/api/worker/{task_id}/search")
    def worker_search(
        task_id: str,
        q: str = "",
        scope: Literal["run", "target"] = "run",
        x_senko_worker_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        task = _worker_task(task_id, x_senko_worker_token)
        run_ids = [task["run_id"]]
        if scope == "target":
            run = store.get_run(task["run_id"])
            if run is not None:
                run_ids = [r["id"] for r in store.list_runs(target_id=run["target_id"])]
        result = {
            "success": True,
            "query": q,
            "logs": board.search(run_ids, q),
            **board.search_board(run_ids, q),
        }
        return dict(masked(task["run_id"], result))

    # Tool library: scripts agents saved for reuse; one library for all targets.

    def _target_secrets(target_id: str | None, run_id: str) -> list[str]:
        run_ids = {run_id}
        if target_id:
            run_ids.update(r["id"] for r in store.list_runs(target_id=target_id))
        return sorted({v for r in run_ids for v in load_redactions(data / "runs" / r)})

    def _clip_line(text: str, limit: int = 300) -> str:
        line = " ".join(text.split())
        return line if len(line) <= limit else line[: limit - 1] + "…"

    def _worker_target(task: dict[str, Any]) -> str | None:
        run = store.get_run(task["run_id"])
        return run["target_id"] if run else None

    @app.post("/api/worker/{task_id}/tools")
    def worker_save_tool(
        task_id: str,
        body: WorkerToolIn,
        x_senko_worker_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        task = _worker_task(task_id, x_senko_worker_token)
        target_id = _worker_target(task)
        secrets_seen = _target_secrets(target_id, task["run_id"])
        fields = redact(
            {"description": body.description, "usage": body.usage, "source": body.source},
            secrets_seen,
        )
        masked_any = fields["source"] != body.source or fields["usage"] != body.usage
        try:
            tool = tools.save(
                name=body.name,
                description=fields["description"],
                language=body.language,
                source=fields["source"],
                usage=fields["usage"],
                tags=body.tags,
                based_on=body.based_on,
                target_id=target_id,
                run_id=task["run_id"],
                agent=body.agent,
            )
        except ToolError as exc:
            return {"success": False, "error": str(exc)}
        if not tool["unchanged"]:
            if tool["created"] and tool.get("based_on"):
                verb = f"adapted {tool['based_on']} into new tool"
            elif tool["created"]:
                verb = "saved new tool"
            else:
                verb = f"updated tool (v{tool['version']})"
            board.add_event(
                task["run_id"],
                actor=role_for_name(body.agent or ""),
                kind="tool",
                summary=_clip_line(
                    f"{body.agent or 'An agent'} {verb} {tool['name']}: {tool['description']}"
                ),
                detail={
                    "tool_id": tool["id"],
                    "name": tool["name"],
                    "version": tool["version"],
                    "based_on": tool.get("based_on") or None,
                },
            )
        result: dict[str, Any] = {
            "success": True,
            "name": tool["name"],
            "version": tool["version"],
            "created": tool["created"],
            "unchanged": tool["unchanged"],
        }
        if masked_any:
            result["note"] = (
                "Secret values of this target (passwords, cookies, tokens) were replaced with "
                "a mask in the saved copy. Pass secrets to the tool as arguments instead."
            )
        return result

    @app.get("/api/worker/{task_id}/tools")
    def worker_list_tools(
        task_id: str,
        q: str = "",
        x_senko_worker_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        task = _worker_task(task_id, x_senko_worker_token)
        found = tools.search(
            query=q[:200],
            target_id=_worker_target(task),
            enabled_only=True,
            limit=TOOL_LIST_LIMIT,
        )
        names = tools.target_names(found)
        return {
            "success": True,
            "query": q,
            "tools": [agent_line(t, names) for t in found],
            "note": "view_tool NAME for source; run_tool NAME ARGS to run. Use one only if it "
            "clearly fits your task.",
        }

    @app.get("/api/worker/{task_id}/tools/{name}")
    def worker_get_tool(
        task_id: str,
        name: str,
        x_senko_worker_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _worker_task(task_id, x_senko_worker_token)
        tool = tools.by_name(name)
        if tool is None or not tool["enabled"]:
            return {"success": False, "error": f"no tool named {name!r}; use list_tools"}
        return {"success": True, **agent_view(tool, tools.target_names([tool]), source=True)}

    @app.post("/api/worker/{task_id}/tools/{name}/used")
    def worker_tool_used(
        task_id: str,
        name: str,
        body: WorkerToolUseIn,
        x_senko_worker_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        _worker_task(task_id, x_senko_worker_token)
        tool = tools.by_name(name)
        if tool is None:
            return {"success": False, "error": "unknown tool"}
        tools.record_use(tool["id"], ok=body.ok, agent=body.agent)
        return {"success": True}

    def _tool_row(
        tool: dict[str, Any], names: dict[str, str], target_id: str | None
    ) -> dict[str, Any]:
        row = {k: v for k, v in tool.items() if k != "source"}
        row["origin_target_name"] = names.get(tool.get("origin_target_id") or "")
        row["target_name"] = names.get(tool.get("target_id") or "")
        row["from_this_target"] = bool(target_id) and target_id in (
            tool.get("origin_target_id"),
            tool.get("target_id"),
        )
        return row

    @app.get("/api/tools")
    def list_tools(target_id: str | None = None, q: str = "") -> dict[str, Any]:
        found = tools.search(query=q[:200], target_id=target_id)
        names = tools.target_names(found)
        return {"tools": [_tool_row(t, names, target_id) for t in found], "limit": MAX_TOOLS}

    def _tool_or_404(tool_id: str) -> dict[str, Any]:
        tool = tools.get(tool_id)
        if tool is None:
            raise HTTPException(status_code=404, detail="tool not found")
        return tool

    @app.get("/api/tools/{tool_id}")
    def get_tool(tool_id: str) -> dict[str, Any]:
        tool = _tool_or_404(tool_id)
        names = tools.target_names([tool])
        return {
            **_tool_row(tool, names, None),
            "source": tool["source"],
            "versions": tools.versions(tool_id),
        }

    @app.get("/api/tools/{tool_id}/versions/{version}")
    def get_tool_version(tool_id: str, version: int) -> dict[str, Any]:
        _tool_or_404(tool_id)
        row = tools.version(tool_id, version)
        if row is None:
            raise HTTPException(status_code=404, detail="version not found")
        return row

    @app.put("/api/tools/{tool_id}/enabled")
    def set_tool_enabled(tool_id: str, body: ToolEnabledIn) -> dict[str, Any]:
        _tool_or_404(tool_id)
        tool = tools.set_enabled(tool_id, body.enabled)
        assert tool is not None
        return _tool_row(tool, tools.target_names([tool]), None)

    @app.delete("/api/tools/{tool_id}")
    def delete_tool(tool_id: str) -> dict[str, Any]:
        _tool_or_404(tool_id)
        tools.delete(tool_id)
        return {"deleted": True}

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "time": time.time()}

    # -- SPA ----------------------------------------------------------------

    if static_dir is not None and (static_dir / "index.html").is_file():
        assets = static_dir / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=assets), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str) -> FileResponse:
            candidate = (static_dir / path).resolve()
            with suppress(ValueError):
                candidate.relative_to(static_dir.resolve())
                if path and candidate.is_file():
                    return FileResponse(candidate)
            return FileResponse(static_dir / "index.html")

    return app


__all__ = ["create_app"]
