"""``senko serve``: run the Senko API and web app."""

from __future__ import annotations

import argparse
import os
from pathlib import Path


def web_bundle_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "web" / "static"


def run_serve(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="senko serve", description="Run the Senko API and web UI."
    )
    parser.add_argument("--host", default=os.environ.get("SENKO_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SENKO_PORT", "8080")))
    parser.add_argument(
        "--data-dir",
        default=os.environ.get("SENKO_DATA_DIR", "senko-data"),
        help="Where the database and run results are stored (default: ./senko-data).",
    )
    args = parser.parse_args(argv)

    import uvicorn  # noqa: PLC0415 - heavy import, only for this command

    from senko.api.app import create_app  # noqa: PLC0415
    from senko.api.docker_launcher import launcher_from_env  # noqa: PLC0415

    # Blackboard-mode workers call back into this API (senko/api/mission.py).
    os.environ.setdefault("SENKO_INTERNAL_URL", f"http://127.0.0.1:{args.port}")
    launcher = launcher_from_env(args.data_dir)  # SENKO_LAUNCHER=docker: one container per run
    app = create_app(args.data_dir, launcher=launcher, static_dir=web_bundle_dir())
    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0
