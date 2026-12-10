"""Senko HTTP API (FastAPI).

Endpoints (all JSON, under ``/api``):

- ``GET/PUT  /settings/llm``             gateway URL, API key, provider, thinking level
- ``POST     /settings/llm/fetch-models`` load the model list from the gateway
- ``GET      /meta``                      guard templates, run levels, thinking levels
- ``POST     /instructions/parse``        split free text into Scope/Exclude/... and validate
- ``GET/POST /projects``, ``GET/DELETE /projects/{id}``
- ``GET/POST /projects/{id}/runs``, ``GET /runs``, ``GET /runs/{id}``, ``POST /runs/{id}/stop``
- ``GET      /runs/{id}/data/{kind}``     live run data (summary, transcript, findings, report)

The browser app (SPA) is served from ``/`` when a built bundle is present.
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from senko.api.db import Store, now
from senko.api.instruction import parse_instruction, validate_project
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
_ACTIVE = ("queued", "running", "stopping")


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


class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    scope: list[str]
    exclude: list[str] = []
    guard_template: str = "strict"
    run_level: str = "med"
    goal: str | None = None
    model: str = ""
    notes: str | None = None
    tenant_id: str | None = None


def create_app(  # noqa: PLR0915 - one closure per route keeps state local
    data_dir: Path | str = "senko-data",
    *,
    launcher: Launcher | None = None,
    static_dir: Path | None = None,
    poll_seconds: float = 2.0,
) -> FastAPI:
    data = Path(data_dir).resolve()
    store = Store(data / "senko.db")
    runner: Launcher = launcher or LocalLauncher()
    stop_event = threading.Event()

    def llm_settings() -> dict[str, Any]:
        return {**DEFAULT_SETTINGS, **(store.get_setting(LLM_KEY) or {})}

    def sync_runs() -> None:
        for run in store.list_runs():
            if run["status"] not in _ACTIVE or not run["handle"]:
                continue
            workdir = data / "runs" / run["id"]
            updates: dict[str, Any] = {}
            run_dir = find_run_dir(workdir)
            if run_dir is not None and run["run_name"] != run_dir.name:
                updates["run_name"] = run_dir.name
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

    app = FastAPI(title="Senko API", version="0.2.0", lifespan=lifespan)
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

    # -- instructions / projects ------------------------------------------

    @app.post("/api/instructions/parse")
    def parse(body: InstructionIn) -> dict[str, Any]:
        parsed = parse_instruction(body.text)
        draft = {
            **parsed,
            "guard_template": parsed["guard_template"] or "strict",
            "run_level": parsed["run_level"] or "med",
            "model": parsed["model"] or llm_settings().get("default_model") or "",
        }
        return {"project": draft, "problems": validate_project(draft)}

    @app.get("/api/projects")
    def list_projects() -> list[dict[str, Any]]:
        return store.list_projects()

    @app.post("/api/projects", status_code=201)
    def create_project(body: ProjectIn) -> dict[str, Any]:
        data = body.model_dump()
        data["scope"] = [s.strip() for s in data["scope"] if s.strip()]
        data["exclude"] = [s.strip() for s in data["exclude"] if s.strip()]
        data["model"] = data["model"] or llm_settings().get("default_model") or ""
        problems = validate_project(data)
        if data["scope"] and not engine_targets(data["scope"]):
            problems.append(
                {"field": "scope", "message": "Add at least one URL, domain or IP (not only CIDR)."}
            )
        if problems:
            raise HTTPException(status_code=422, detail=problems)
        return store.create_project(data)

    @app.get("/api/projects/{project_id}")
    def get_project(project_id: str) -> dict[str, Any]:
        project = store.get_project(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="project not found")
        return {**project, "runs": store.list_runs(project_id)}

    @app.delete("/api/projects/{project_id}", status_code=204)
    def delete_project(project_id: str) -> None:
        if any(r["status"] in _ACTIVE for r in store.list_runs(project_id)):
            raise HTTPException(status_code=409, detail="stop the project's runs first")
        if not store.delete_project(project_id):
            raise HTTPException(status_code=404, detail="project not found")

    # -- runs ---------------------------------------------------------------

    @app.post("/api/projects/{project_id}/runs", status_code=201)
    def start_run(project_id: str) -> dict[str, Any]:
        project = store.get_project(project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="project not found")
        llm = llm_settings()
        if not project["model"]:
            raise HTTPException(status_code=422, detail="the project has no model")
        if not llm.get("gateway_url") and not llm.get("api_key"):
            raise HTTPException(status_code=422, detail="configure LLM Settings first")
        run = store.create_run(
            project_id, max_turns=max_turns_for(project["run_level"]), model=project["model"]
        )
        spec = build_run_spec(project, run, llm, data)
        try:
            handle = runner.start(spec)
        except Exception as exc:
            store.update_run(run["id"], status="failed", error=str(exc), ended_at=now())
            raise HTTPException(status_code=500, detail="the run could not start") from exc
        store.update_run(run["id"], handle=handle, status="running", started_at=now())
        return store.get_run(run["id"]) or run

    @app.get("/api/projects/{project_id}/runs")
    def project_runs(project_id: str) -> list[dict[str, Any]]:
        return store.list_runs(project_id)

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
