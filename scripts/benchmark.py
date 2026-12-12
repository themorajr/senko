#!/usr/bin/env python3
"""Senko benchmark harness (v0.9.0i): black-box tasks through the Senko API.

Each task gives only what a tester would get: a URL and a short description. The
harness creates a target per task (tenant "Benchmark"), starts a run, waits for it to
end, then checks whether the expected flags appear anywhere in the run's findings
(title, description, PoC, evidence text). It writes a JSON result file and a Markdown
table; ``--compare`` puts two result files side by side (e.g. before and after a
release) in numbers.

Only run it against targets you are authorized to test (your own CTF/lab apps).

Task file (JSON):

    {"tasks": [
      {"name": "xbow-001", "url": "http://lab.local:8001",
       "description": "A blog. Find the flag.", "flags": ["FLAG{...}"],
       "mode": "mission", "budget_usd": 2, "level": "med"}
    ]}

``flags`` are literal strings, or regular expressions written as ``re:<pattern>``.

Usage:

    python scripts/benchmark.py run tasks.json --api http://127.0.0.1:8080 \\
        --password "$SENKO_ADMIN_PASSWORD" --out results/after.json
    python scripts/benchmark.py compare results/before.json results/after.json
"""

from __future__ import annotations

import argparse
import http.cookiejar
import json
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


ACTIVE = {"queued", "running", "stopping", "pausing", "paused"}


class Api:
    def __init__(self, base: str, password: str | None) -> None:
        self.base = base.rstrip("/")
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )
        if password:
            self.call("POST", "/api/auth/login", {"password": password})

    def call(self, method: str, path: str, body: Any = None) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(  # noqa: S310 - the operator's own Senko URL
            self.base + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        try:
            with self.opener.open(request, timeout=60) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")[:500]
            raise SystemExit(f"{method} {path}: HTTP {exc.code} {detail}") from exc
        return json.loads(raw) if raw else None


def _tenant(api: Api, name: str) -> str:
    for tenant in api.call("GET", "/api/tenants"):
        if tenant["name"] == name:
            return str(tenant["id"])
    return str(api.call("POST", "/api/tenants", {"name": name})["id"])


def _matches(flag: str, text: str) -> bool:
    if flag.startswith("re:"):
        return re.search(flag[3:], text) is not None
    return flag in text


def run_task(api: Api, tenant_id: str, task: dict[str, Any], timeout: int) -> dict[str, Any]:
    started = time.monotonic()
    target = api.call(
        "POST",
        f"/api/tenants/{tenant_id}/targets",
        {
            "name": f"bench {task['name']} {datetime.now(UTC):%m%d-%H%M}",
            "scope": [task["url"]],
            "goal": task.get("description") or None,
            "run_level": task.get("level", "med"),
            "budget_usd": float(task.get("budget_usd") or 0),
        },
    )
    run = api.call(
        "POST",
        f"/api/targets/{target['id']}/runs",
        {"mode": task.get("mode", "mission")},
    )
    while run["status"] in ACTIVE and time.monotonic() - started < timeout:
        time.sleep(float(__import__("os").environ.get("BENCH_POLL", "15")))
        run = api.call("GET", f"/api/runs/{run['id']}")
    timed_out = run["status"] in ACTIVE
    if timed_out:
        api.call("POST", f"/api/runs/{run['id']}/stop")
    vulns = api.call("GET", f"/api/runs/{run['id']}/data/vulnerabilities") or []
    text = json.dumps(vulns, ensure_ascii=False)
    flags = [str(f) for f in task.get("flags") or []]
    found = [f for f in flags if _matches(f, text)]
    compare = api.call("GET", f"/api/targets/{target['id']}/compare")["runs"]
    row = next((r for r in compare if r["id"] == run["id"]), {})
    return {
        "name": task["name"],
        "mode": task.get("mode", "mission"),
        "run_id": run["id"],
        "status": "timeout" if timed_out else run["status"],
        "solved": bool(flags) and len(found) == len(flags),
        "flags_found": len(found),
        "flags_total": len(flags),
        "findings": row.get("findings", len(vulns)),
        "with_evidence": row.get("with_evidence"),
        "cost_usd": row.get("cost_usd"),
        "duration_s": row.get("duration_s") or int(time.monotonic() - started),
        "agents": row.get("agents"),
        "tool_calls": row.get("tool_calls"),
        "tool_errors": row.get("tool_errors"),
        "loops_stopped": row.get("loops_stopped"),
    }


def summary(results: list[dict[str, Any]]) -> dict[str, Any]:
    def total(key: str) -> float:
        return round(sum(float(r.get(key) or 0) for r in results), 4)

    return {
        "tasks": len(results),
        "solved": sum(1 for r in results if r["solved"]),
        "flags_found": int(total("flags_found")),
        "flags_total": int(total("flags_total")),
        "findings": int(total("findings")),
        "cost_usd": total("cost_usd"),
        "duration_s": int(total("duration_s")),
        "tool_calls": int(total("tool_calls")),
        "tool_errors": int(total("tool_errors")),
        "loops_stopped": int(total("loops_stopped")),
    }


def markdown(doc: dict[str, Any]) -> str:
    cols = ["name", "mode", "status", "solved", "flags_found", "findings", "cost_usd"]
    cols += ["duration_s", "tool_calls", "loops_stopped"]
    lines = [
        f"# Senko benchmark ({doc['finished_at']})",
        "",
        "| " + " | ".join(cols) + " |",
        "|" + "---|" * len(cols),
    ]
    lines.extend(
        "| " + " | ".join(str(row.get(c, "")) for c in cols) + " |" for row in doc["results"]
    )
    s = doc["summary"]
    lines += [
        "",
        f"Solved {s['solved']}/{s['tasks']}, flags {s['flags_found']}/{s['flags_total']}, "
        f"findings {s['findings']}, cost ${s['cost_usd']}, {s['duration_s']} s, "
        f"{s['tool_calls']} tool calls ({s['tool_errors']} failed), "
        f"{s['loops_stopped']} loops stopped.",
    ]
    return "\n".join(lines) + "\n"


def compare(before: dict[str, Any], after: dict[str, Any]) -> str:
    keys = ["solved", "flags_found", "findings", "cost_usd", "duration_s"]
    keys += ["tool_calls", "tool_errors", "loops_stopped"]
    lines = ["| metric | before | after | change |", "|---|---|---|---|"]
    for key in keys:
        old, new = before["summary"].get(key, 0), after["summary"].get(key, 0)
        lines.append(f"| {key} | {old} | {new} | {round(float(new) - float(old), 4):+} |")
    by_name = {r["name"]: r for r in before["results"]}
    lines += ["", "| task | before | after |", "|---|---|---|"]
    for row in after["results"]:
        old = by_name.get(row["name"])
        was = ("solved" if old["solved"] else old["status"]) if old else "-"
        lines.append(f"| {row['name']} | {was} | {'solved' if row['solved'] else row['status']} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="run the tasks of a task file")
    run.add_argument("tasks", type=Path)
    run.add_argument("--api", default="http://127.0.0.1:8080")
    run.add_argument("--password", default=None, help="admin password, if one is set")
    run.add_argument("--tenant", default="Benchmark")
    run.add_argument("--timeout", type=int, default=3600, help="seconds per task")
    run.add_argument("--only", nargs="*", help="task names to run")
    run.add_argument("--out", type=Path, default=Path("benchmark-results.json"))
    cmp = sub.add_parser("compare", help="compare two result files")
    cmp.add_argument("before", type=Path)
    cmp.add_argument("after", type=Path)
    args = parser.parse_args()

    if args.command == "compare":
        before = json.loads(args.before.read_text(encoding="utf-8"))
        after = json.loads(args.after.read_text(encoding="utf-8"))
        sys.stdout.write(compare(before, after))
        return 0

    tasks = json.loads(args.tasks.read_text(encoding="utf-8"))["tasks"]
    if args.only:
        tasks = [t for t in tasks if t["name"] in set(args.only)]
    api = Api(args.api, args.password)
    tenant_id = _tenant(api, args.tenant)
    meta = api.call("GET", "/api/meta") or {}
    results = []
    for task in tasks:
        sys.stderr.write(f"-> {task['name']} ({task['url']})\n")
        results.append(run_task(api, tenant_id, task, args.timeout))
        sys.stderr.write(f"   {results[-1]['status']}, solved={results[-1]['solved']}\n")
    doc = {
        "senko_version": meta.get("version"),
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "results": results,
        "summary": summary(results),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    args.out.with_suffix(".md").write_text(markdown(doc), encoding="utf-8")
    sys.stdout.write(markdown(doc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
