"""Senko HTTP API (FastAPI).

Endpoints (all JSON, under ``/api``):

- ``GET/PUT  /settings/llm``              gateway URL, API key, provider, thinking level
- ``POST     /settings/llm/fetch-models`` load the model list from the gateway
- ``GET      /meta``                       guard templates, run levels, thinking levels
- ``POST     /instructions/parse``         split free text into Scope/Exclude/... and validate
- ``GET/POST /tenants``, ``GET/PUT/DELETE /tenants/{id}``, ``GET /tenants/{id}/dashboard``
- ``GET/POST /tenants/{id}/targets``, ``GET/DELETE /targets/{id}``, ``GET /targets/{id}/findings``
- ``GET/POST /targets/{id}/runs``, ``GET /runs``, ``GET /runs/{id}``, ``POST /runs/{id}/stop``
- ``GET      /runs/{id}/data/{kind}``      live run data (summary, transcript, findings, report)
- ``GET      /runs/{id}/findings/{fid}``   one finding in full
- ``GET      /runs/{id}/flow``             agent-flow graph + live agent list
- ``GET      /runs/{id}/agents/{aid}/events``  one agent's live transcript
- ``GET/POST /runs/{id}/steer``            operator instructions to running agents
- ``GET      /targets/{id}/live``          the run a target page should show live

The browser app (SPA) is served from ``/`` when a built bundle is present.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from senko.api.db import Store, compact_findings, now
from senko.api.flow import FlowCache, agent_events, read_steering
from senko.api.insights import ACTIVE, current_run, target_summary, tenant_dashboard, tenant_summary
from senko.api.instruction import parse_instruction, validate_target
from senko.api.levels import RUN_LEVELS, max_turns_for
from senko.api.llm import (
    DEFAULT_SETTINGS,
    PROVIDERS,
    THINKING_LEVELS,
    FetchError,
    fetch_models,
    public_settings,
)
from senko.api.runs import LocalLauncher, build_run_spec, engine_targets, find_run_dir, log_tail
from strix.core.operator_inbox import (
    DONE_DIR_NAME,
    MAX_MESSAGE_CHARS,
    inbox_dir,
    write_json_atomic,
)
from strix.core.scope_guard import TEMPLATES
from strix.interface.viewer.transcript import (
    build_run_state,
    read_report_markdown,
    read_run_summary,
    read_vulnerabilities,
)


if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from senko.api.runs import Launcher


logger = logging.getLogger(__name__)

LLM_KEY = "llm"
_ACTIVE = ACTIVE


class LlmSettingsIn(BaseModel):
    gateway_url: str = ""
    api_key: str | None = Field(default=None, description="Omit to keep the stored key")
    provider: Literal["openai", "anthropic"] = "openai"
    thinking_level: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"] = "high"
    default_model: str = ""


class FetchModelsIn(BaseModel):
    gateway_url: str | None = None
    api_key: str | None = None
    provider: Literal["openai", "anthropic"] | None = None


class InstructionIn(BaseModel):
    text: str


class TenantIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    contact: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=4000)


class SteerIn(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    agent_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_-]{1,64}$")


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


def create_app(  # noqa: PLR0915 - one closure per route keeps state local
    data_dir: Path | str = "senko-data",
    *,
    launcher: Launcher | None = None,
    static_dir: Path | None = None,
    poll_seconds: float = 2.0,
    steer_wait_seconds: float = 4.0,
) -> FastAPI:
    data = Path(data_dir).resolve()
    store = Store(data / "senko.db")
    runner: Launcher = launcher or LocalLauncher()
    stop_event = threading.Event()
    flows = FlowCache()

    def llm_settings() -> dict[str, Any]:
        return {**DEFAULT_SETTINGS, **(store.get_setting(LLM_KEY) or {})}

    def sync_runs() -> None:
        for run in store.list_runs():
            if run["status"] not in _ACTIVE or not run["handle"]:
                continue
            workdir = data / "runs" / run["id"]
            updates: dict[str, Any] = {}
            run_dir = find_run_dir(workdir)
            if run_dir is not None:
                if run["run_name"] != run_dir.name:
                    updates["run_name"] = run_dir.name
                findings = compact_findings(read_vulnerabilities(run_dir))
                if findings != run["findings"]:
                    updates["findings"] = findings
            code = runner.poll(run["handle"])
            if code is not None:
                summary = read_run_summary(run_dir) if run_dir else {}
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
            elif run["status"] == "queued":
                updates["status"] = "running"
            store.update_run(run["id"], **updates)

    def poll_loop() -> None:
        while not stop_event.wait(poll_seconds):
            try:
                sync_runs()
            except Exception:
                logger.exception("run sync failed")

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        thread = threading.Thread(target=poll_loop, name="senko-run-sync", daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop_event.set()
            store.close()

    app = FastAPI(title="Senko API", version="0.5.0", lifespan=lifespan)
    app.state.store = store
    app.state.sync_runs = sync_runs

    # -- meta / settings ---------------------------------------------------

    @app.get("/api/meta")
    def meta() -> dict[str, Any]:
        return {
            "guard_templates": [{"id": k, **v} for k, v in TEMPLATES.items()],
            "run_levels": [{"id": k, **v} for k, v in RUN_LEVELS.items()],
            "thinking_levels": list(THINKING_LEVELS),
            "providers": list(PROVIDERS),
        }

    @app.get("/api/settings/llm")
    def get_llm() -> dict[str, Any]:
        return public_settings(llm_settings())

    @app.put("/api/settings/llm")
    def put_llm(body: LlmSettingsIn) -> dict[str, Any]:
        current = llm_settings()
        update = body.model_dump()
        if body.api_key is None:
            update["api_key"] = current.get("api_key", "")
        if update["gateway_url"] != current.get("gateway_url"):
            update["models"] = []
            update["fetched_at"] = None
        merged = {**current, **update}
        store.set_setting(LLM_KEY, merged)
        return public_settings(merged)

    @app.post("/api/settings/llm/fetch-models")
    def fetch(body: FetchModelsIn) -> dict[str, Any]:
        current = llm_settings()
        gateway = body.gateway_url or current["gateway_url"]
        key = body.api_key if body.api_key is not None else current["api_key"]
        provider = body.provider or current["provider"]
        try:
            models = fetch_models(gateway, key, provider)
        except FetchError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        merged = {
            **current,
            "gateway_url": gateway,
            "api_key": key,
            "provider": provider,
            "models": models,
            "fetched_at": now(),
        }
        if merged["default_model"] not in models:
            merged["default_model"] = models[0]
        store.set_setting(LLM_KEY, merged)
        return public_settings(merged)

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
        return {"target": draft, "problems": validate_target(draft)}

    # -- tenants ----------------------------------------------------------------

    def _tenant_or_404(tenant_id: str) -> dict[str, Any]:
        tenant = store.get_tenant(tenant_id)
        if tenant is None:
            raise HTTPException(status_code=404, detail="tenant not found")
        return tenant

    @app.get("/api/tenants")
    def list_tenants() -> list[dict[str, Any]]:
        return [
            tenant_summary(t, store.list_targets(t["id"]), store.list_runs(tenant_id=t["id"]))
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
        return tenant_summary(
            tenant, store.list_targets(tenant_id), store.list_runs(tenant_id=tenant_id)
        )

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
            store.list_runs(tenant_id=tenant_id),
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
        runs = store.list_runs(tenant_id=tenant_id)
        return [
            target_summary(t, [r for r in runs if r["target_id"] == t["id"]])
            for t in store.list_targets(tenant_id)
        ]

    @app.post("/api/tenants/{tenant_id}/targets", status_code=201)
    def create_target(tenant_id: str, body: TargetIn) -> dict[str, Any]:
        _tenant_or_404(tenant_id)
        data = body.model_dump()
        data["scope"] = [s.strip() for s in data["scope"] if s.strip()]
        data["exclude"] = [s.strip() for s in data["exclude"] if s.strip()]
        data["model"] = data["model"] or llm_settings().get("default_model") or ""
        data["name"] = data["name"].strip() or (data["scope"][0] if data["scope"] else "")
        problems = validate_target(data)
        if len(data["scope"]) > 1 and not data["bulk"]:
            problems.append(
                {"field": "scope", "message": "One target at a time. Tick Bulk to add several."}
            )
        if data["scope"] and not engine_targets(data["scope"]):
            problems.append(
                {"field": "scope", "message": "Add at least one URL, domain or IP (not only CIDR)."}
            )
        if problems:
            raise HTTPException(status_code=422, detail=problems)
        return store.create_target(tenant_id, data)

    @app.get("/api/targets/{target_id}")
    def get_target(target_id: str) -> dict[str, Any]:
        target = _target_or_404(target_id)
        runs = store.list_runs(target_id=target_id)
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
    def target_findings(target_id: str, run_id: str | None = None) -> dict[str, Any]:
        _target_or_404(target_id)
        runs = store.list_runs(target_id=target_id)
        run = next((r for r in runs if r["id"] == run_id), None) if run_id else current_run(runs)
        if run is None:
            return {"run_id": None, "findings": []}
        return {"run_id": run["id"], "run_status": run["status"], "findings": run["findings"]}

    # -- runs ---------------------------------------------------------------

    @app.post("/api/targets/{target_id}/runs", status_code=201)
    def start_run(target_id: str) -> dict[str, Any]:
        target = _target_or_404(target_id)
        llm = llm_settings()
        if not target["model"]:
            raise HTTPException(status_code=422, detail="the target has no model")
        if not llm.get("gateway_url") and not llm.get("api_key"):
            raise HTTPException(status_code=422, detail="configure LLM Settings first")
        if any(r["status"] in _ACTIVE for r in store.list_runs(target_id=target_id)):
            raise HTTPException(status_code=409, detail="this target already has a run in progress")
        run = store.create_run(
            target_id, max_turns=max_turns_for(target["run_level"]), model=target["model"]
        )
        spec = build_run_spec(target, run, llm, data, store.get_tenant(target["tenant_id"]))
        try:
            handle = runner.start(spec)
        except Exception as exc:
            store.update_run(run["id"], status="failed", error=str(exc), ended_at=now())
            raise HTTPException(status_code=500, detail="the run could not start") from exc
        store.update_run(run["id"], handle=handle, status="running", started_at=now())
        return store.get_run(run["id"]) or run

    @app.get("/api/targets/{target_id}/runs")
    def target_runs(target_id: str) -> list[dict[str, Any]]:
        return store.list_runs(target_id=target_id)

    @app.get("/api/runs")
    def all_runs() -> list[dict[str, Any]]:
        return store.list_runs()

    def _run_or_404(run_id: str) -> dict[str, Any]:
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        return run

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        return _run_or_404(run_id)

    @app.post("/api/runs/{run_id}/stop")
    def stop_run(run_id: str) -> dict[str, Any]:
        run = _run_or_404(run_id)
        if run["status"] not in _ACTIVE:
            raise HTTPException(status_code=409, detail=f"run is already {run['status']}")
        store.update_run(run_id, status="stopping")
        if run["handle"]:
            threading.Thread(target=runner.stop, args=(run["handle"],), daemon=True).start()
        return _run_or_404(run_id)

    @app.get("/api/runs/{run_id}/data/{kind}")
    def run_data(run_id: str, kind: str) -> Any:
        _run_or_404(run_id)
        run_dir = find_run_dir(data / "runs" / run_id)
        if run_dir is None:
            return {"ready": False}
        if kind == "summary":
            return read_run_summary(run_dir)
        if kind == "transcript":
            return build_run_state(run_dir)
        if kind == "vulnerabilities":
            return read_vulnerabilities(run_dir)
        if kind == "report":
            return {"markdown": read_report_markdown(run_dir)}
        raise HTTPException(status_code=404, detail="unknown data kind")

    @app.get("/api/runs/{run_id}/findings/{finding_id}")
    def run_finding(run_id: str, finding_id: str) -> dict[str, Any]:
        _run_or_404(run_id)
        run_dir = find_run_dir(data / "runs" / run_id)
        vulns = read_vulnerabilities(run_dir) if run_dir else []
        for vuln in vulns:
            if isinstance(vuln, dict) and str(vuln.get("id")) == finding_id:
                return vuln
        raise HTTPException(status_code=404, detail="finding not found")

    # -- live view, agent flow, steering -------------------------------------

    def _run_dir_of(run_id: str) -> Path | None:
        return find_run_dir(data / "runs" / run_id)

    def _flow_payload(run: dict[str, Any]) -> dict[str, Any]:
        run_dir = _run_dir_of(run["id"])
        base = {
            "run_id": run["id"],
            "run_status": run["status"],
            "active": run["status"] in _ACTIVE,
        }
        if run_dir is None:
            return {**base, "ready": False, "nodes": [], "edges": [], "agents": [], "steering": []}
        return {**base, **flows.get(run_dir)}

    @app.get("/api/runs/{run_id}/flow")
    def run_flow(run_id: str) -> dict[str, Any]:
        return _flow_payload(_run_or_404(run_id))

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
        run_dir = _run_dir_of(run_id)
        if run_dir is None:
            return {"agent": None, "events": [], "truncated": False}
        return agent_events(run_dir, agent_id, after=max(0, after))

    @app.get("/api/runs/{run_id}/steer")
    def list_steering(run_id: str) -> list[dict[str, Any]]:
        _run_or_404(run_id)
        run_dir = _run_dir_of(run_id)
        return read_steering(run_dir) if run_dir else []

    @app.post("/api/runs/{run_id}/steer", status_code=202)
    def steer(run_id: str, body: SteerIn) -> dict[str, Any]:
        run = _run_or_404(run_id)
        if run["status"] not in ("running", "queued"):
            raise HTTPException(status_code=409, detail=f"run is {run['status']}")
        run_dir = _run_dir_of(run_id)
        if run_dir is None:
            raise HTTPException(status_code=409, detail="the run has not started its agents yet")
        message = body.message.strip()
        if not message:
            raise HTTPException(status_code=422, detail="write an instruction")
        steer_id = f"st_{secrets.token_hex(6)}"
        item = {
            "id": steer_id,
            "agent_id": body.agent_id,
            "message": message,
            "created_at": now(),
        }
        folder = inbox_dir(run_dir)
        write_json_atomic(folder / f"{steer_id}.json", item)
        # The engine polls every second; wait briefly so the answer is final.
        done = folder / DONE_DIR_NAME / f"{steer_id}.json"
        deadline = time.monotonic() + steer_wait_seconds
        while time.monotonic() < deadline:
            if done.is_file():
                with suppress(OSError, ValueError):
                    return dict(json.loads(done.read_text(encoding="utf-8")))
            time.sleep(0.2)
        return {**item, "status": "queued", "error": None}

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
