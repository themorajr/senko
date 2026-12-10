"""Turn a Senko target into a Strix engine run, and launch it.

A run gets its own working directory. The engine writes its results under
``<workdir>/strix_runs/<run_name>/``, so every run is isolated on disk. The
launcher is pluggable: ``LocalLauncher`` starts the engine as a subprocess on
this machine; the Docker launcher (one container per run) comes in STEP 4.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess  # nosec B404 - launches the engine with an argv list, never a shell
import sys
import threading
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol

from senko.api.auth import instruction_section
from senko.api.levels import RUN_LEVELS
from senko.api.llm import engine_env


if TYPE_CHECKING:
    from pathlib import Path
from strix.core.paths import RUNS_DIR_NAME, run_record_path


@dataclass
class RunSpec:
    run_id: str
    workdir: Path
    argv: list[str]
    env: dict[str, str]
    files: dict[str, str] = field(default_factory=dict)


OPERATOR_CHANNEL = [
    "",
    "## Operator channel (Thunderline)",
    "A human operator watches this scan in Senko and may write to you. A message marked",
    "[Operator message via Thunderline] expects an answer: reply briefly with",
    "reply_to_operator (what you are doing, what you found, or what you changed), then",
    "carry on. [Operator instruction] messages are orders: follow them.",
    "If you are blocked on something only a human can give (an OTP sent by SMS or e-mail,",
    "a CAPTCHA), call request_operator_input: only you pause, until the operator answers or",
    "the timeout passes. On timeout, continue with work that needs no login.",
]


def _instruction_text(
    target: dict[str, Any],
    tenant: dict[str, Any] | None = None,
    auth: dict[str, Any] | None = None,
) -> str:
    level = RUN_LEVELS[target["run_level"]]
    lines = [f"# Senko target: {target['name']}"]
    if tenant:
        lines += ["", f"Client: {tenant['name']}"]
    lines += [
        "",
        "## Scope (authorized targets)",
        *[f"- {item}" for item in target["scope"]],
    ]
    if target.get("exclude"):
        lines += ["", "## Exclude (never touch)", *[f"- {item}" for item in target["exclude"]]]
    lines += ["", f"## Guard template: {target['guard_template']}"]
    lines += ["", f"## Run level: {level['label']} ({level['max_turns']} turns per agent)"]
    if level["needs_goal"]:
        lines += [
            "",
            "## Goal",
            str(target.get("goal") or "").strip(),
            "",
            "Keep working until this goal is achieved. Do not call finish_scan before the",
            "goal is met unless every in-scope avenue is exhausted; then explain why.",
        ]
    if target.get("notes"):
        lines += ["", "## Notes from the operator", str(target["notes"]).strip()]
    lines += instruction_section(auth or {})
    lines += OPERATOR_CHANNEL
    return "\n".join(lines) + "\n"


def engine_targets(scope: list[str]) -> list[str]:
    """Scope entries the engine can take as ``--target`` (CIDR ranges are not)."""
    return [item for item in scope if "/" not in item or "://" in item]


def build_run_spec(
    target: dict[str, Any],
    run: dict[str, Any],
    llm: dict[str, Any],
    data_dir: Path,
    tenant: dict[str, Any] | None = None,
    *,
    auth: dict[str, Any] | None = None,
) -> RunSpec:
    workdir = data_dir / "runs" / run["id"]
    guard = {
        "template": target["guard_template"],
        "scope": target["scope"],
        "exclude": target.get("exclude") or [],
    }
    argv = [sys.executable, "-c", "from strix.interface.main import main; main()", "-n"]
    for item in engine_targets(target["scope"]):
        argv += ["--target", item]
    argv += [
        "--instruction-file",
        str(workdir / "instruction.md"),
        "--max-turns",
        str(run["max_turns"]),
        "--scan-mode",
        "deep",
    ]
    budget = float(run.get("budget_usd") or 0)
    if budget > 0:  # 0 = unlimited
        argv += ["--max-budget", f"{budget:g}"]
    env = {
        **engine_env(llm, run["model"]),
        "SENKO_GUARD_FILE": str(workdir / "guard.json"),
        "STRIX_TELEMETRY": "0",
        "NO_COLOR": "1",
        "PYTHONUNBUFFERED": "1",
    }
    if auth and auth.get("otp_mode") == "totp" and auth.get("totp_secret"):
        # Only the generate_totp tool reads it; it never enters the conversation.
        env["SENKO_TOTP_SECRET"] = str(auth["totp_secret"])
    return RunSpec(
        run_id=run["id"],
        workdir=workdir,
        argv=argv,
        env=env,
        files={
            "instruction.md": _instruction_text(target, tenant, auth),
            "guard.json": json.dumps(guard, indent=2),
        },
    )


def log_tail(workdir: Path, lines: int = 12) -> str | None:
    """Last meaningful lines of the engine log, for a failed run's error."""
    try:
        text = (workdir / "engine.log").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    kept = [ln.strip(" │╭╮╰╯─") for ln in text.splitlines()]
    kept = [ln for ln in kept if ln.strip()]
    return "\n".join(kept[-lines:]) or None


def find_run_dir(workdir: Path) -> Path | None:
    base = workdir / RUNS_DIR_NAME
    if not base.is_dir():
        return None
    dirs = [d for d in base.iterdir() if run_record_path(d).is_file()]
    return max(dirs, key=lambda d: run_record_path(d).stat().st_mtime) if dirs else None


class Launcher(Protocol):
    def start(self, spec: RunSpec) -> str: ...

    def poll(self, handle: str) -> int | None:
        """None while running, else the exit code."""
        ...

    def stop(self, handle: str) -> None: ...


class LocalLauncher:
    """Runs the engine as a child process of the API (development / single host)."""

    def __init__(self) -> None:
        self._procs: dict[str, subprocess.Popen[bytes]] = {}
        self._lock = threading.Lock()

    def start(self, spec: RunSpec) -> str:
        spec.workdir.mkdir(parents=True, exist_ok=True)
        for name, content in spec.files.items():
            (spec.workdir / name).write_text(content, encoding="utf-8")
        log = (spec.workdir / "engine.log").open("ab")
        env = {**os.environ, **spec.env}
        proc = subprocess.Popen(  # noqa: S603  # nosec B603
            spec.argv,
            cwd=spec.workdir,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        log.close()
        handle = f"pid:{proc.pid}"
        with self._lock:
            self._procs[handle] = proc
        return handle

    def poll(self, handle: str) -> int | None:
        proc = self._procs.get(handle)
        if proc is None:
            return -1  # unknown after an API restart: treat as ended
        return proc.poll()

    def stop(self, handle: str) -> None:
        proc = self._procs.get(handle)
        if proc is None or proc.poll() is not None:
            return
        try:
            killpg = getattr(os, "killpg", None)
            if killpg is not None:
                killpg(proc.pid, signal.SIGINT)  # let the engine wind down and write its report
            else:
                proc.terminate()
            proc.wait(timeout=30)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            proc.kill()
