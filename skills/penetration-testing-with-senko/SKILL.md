---
name: penetration-testing-with-senko
description: Pentest a web app, API, codebase, repository, URL, domain, or IP with Senko — autonomous AI penetration testing that exploits and proves vulnerabilities (OWASP Top 10 and beyond — injection, XSS, SSRF, auth/access-control flaws, IDOR, business logic) instead of just flagging them. Runs self-hosted, from the Senko web UI or the headless CLI, and returns validated findings with proof-of-concept exploits (Markdown, JSON, CSV, SARIF). Use when the user asks to pentest, hack, security-scan, security-audit, or find vulnerabilities in an app, API, website, or repo.
license: Apache-2.0
metadata:
  author: kaolat
  based-on: usestrix/strix (Apache-2.0)
  homepage: https://github.com/themorajr/senko
---

# Run a Senko pentest

Senko runs autonomous AI pentesting agents that dynamically exploit a target and only report findings validated with a working proof-of-concept. It is self-hosted (Docker sandbox, your own LLM key) and has **two front ends on the same engine**:

- **Senko web UI** (Docker Compose, port 8080) — tenants (clients) and their targets, Mission runs where a team of agents works together (Nexus leads, Cortex plans, Strikers test, the Sentinel verifies findings), live agent flow, Thunderline chat with the agents, finding status (open/retest/fixed), traffic log, and HTML/Markdown/CSV reports. Best for client work and anything a person follows.
- **Headless CLI** (`senko -n ...`) — one scan from a terminal, script, or CI job. Best for a dev loop or a pipeline gate.

Both write the same artifacts (`strix_runs/<run>/`), so findings line up.

---

# Option A — Headless CLI

## Prerequisites

1. **Docker running** — check with `docker info`. The first scan pulls the sandbox image automatically.
2. **Senko installed** — check with `senko --version`. Install if missing:
   ```bash
   uv tool install git+https://github.com/themorajr/senko.git   # or: pipx install git+https://github.com/themorajr/senko.git
   ```
3. **LLM configured** — two environment variables:
   ```bash
   export STRIX_LLM="openrouter/z-ai/glm-5.3"      # any LiteLLM model id (openai/..., anthropic/..., openrouter/...)
   export LLM_API_KEY="<provider api key>"
   ```
   Ask the user for these if unset. Never hardcode or commit keys.

## Running a scan

Always use `-n` (non-interactive/headless) — the default TUI blocks agents. Always set `--max-budget` unless the user says otherwise.

```bash
# Local code (white-box)
senko -n -t ./ --scan-mode standard --max-budget 10

# Deployed app / API (black-box)
senko -n -t https://staging.example.com --max-budget 20

# Repo + deployed app together (best coverage)
senko -n -t https://github.com/org/app -t https://staging.example.com

# Focused testing with credentials or scope hints
senko -n -t https://app.example.com \
  --instruction "Use credentials user@example.com:pass123. Focus on IDOR and auth bypass."

# API spec as a first-class target (OpenAPI/Swagger or a Postman collection export)
senko -n -t ./openapi.yaml -t https://api.staging.example.com

# Many targets from a file, one per line
senko -n --target-list ./targets.txt --max-budget 30

# Give the agents a file to work with (wordlist, spec, notes) without making it a target
senko -n -t https://staging.example.com --workspace-file ./wordlist.txt --max-budget 20
```

A local path passed with `-t` is mounted into the sandbox **writable** — the agents can read and modify it, so point at a clean checkout, not uncommitted work you care about.

Key flags:

| Flag | Meaning |
|---|---|
| `-t, --target` | URL, repo URL, local path, domain, IP, OpenAPI/Postman spec, or `postman://<uuid>`. Repeatable. |
| `--target-list PATH` | File of targets, one per line (`#` comments allowed). Repeatable, combines with `-t`. |
| `-n, --non-interactive` | Headless, exits on completion. Required for agents. |
| `-m, --scan-mode` | `quick` (minutes) / `standard` (~30 min) / `deep` (hours, default). |
| `--instruction` / `--instruction-file` | Credentials, focus areas, scope rules. |
| `--workspace-file PATH[:DEST]` | Copy a file from this machine into `/workspace` before the scan, for a wordlist, a spec, or notes. Repeatable. |
| `--max-budget USD` | Hard LLM spend cap; scan wraps up cleanly at the limit. |
| `--max-turns N` | Per-agent turn cap (default 500). |
| `--fail-on SEVERITY` | Headless only: exit `2` only for findings at or above `critical`/`high`/`medium`/`low`/`info`. Default: any finding. |
| `-r`, `--resume RUN_NAME` | Resume a prior run from `strix_runs/`, with its agent history and targets. Cannot be combined with `-t`. |
| `--scope-mode` | For code targets: `auto` (diff-scope in CI/headless), `diff` (force changed files only), `full` (whole tree). |
| `--diff-base REF` | Branch or commit that `diff` scope compares against. Defaults to the repo's default branch. |

Scans take minutes (`quick`) to hours (`deep`). Run them in the background and poll for completion rather than blocking.

### Exit codes (headless)

- `0` — finished with no validated vulnerabilities **in what was analyzed** (with `--fail-on`, none at or above the threshold; lower ones are still in the artifacts)
- `1` — fatal error (missing env vars, Docker down, bad config)
- `2` — vulnerabilities found (with `--fail-on`, at least one at or above that severity)

A `0` is not proof of full coverage: if `--max-budget`/`--max-turns` is reached before the scan completes, it wraps up early and still exits `0`. When you need assurance the scan finished, give it enough budget and check `strix_runs/<run>/run.json`: a hard budget stop leaves `status: "stopped"`, but an agent that wrapped up early on a budget *warning* still calls `finish_scan` and records `"completed"` — so also sanity-check the run's cost against `--max-budget` and the report's stated coverage before treating a clean result as full coverage.

### Reading results

Artifacts land in `strix_runs/<run-name>/`:

| File | Contents |
|---|---|
| `penetration_test_report.md` | Executive report — read this first. |
| `vulnerabilities/*.md` | One file per validated finding, with PoC and remediation. |
| `vulnerabilities.json` / `vulnerabilities.csv` | All findings as structured JSON / CSV index. |
| `findings.sarif` | SARIF 2.1.0 for GitHub code scanning / ASPM ingestion. |
| `run.json` | Run metadata, status, targets, usage/cost. |

---

# Option B — Senko web UI

```bash
git clone https://github.com/themorajr/senko.git && cd senko
docker compose --profile build build     # api, worker and sandbox images
docker compose up -d                     # http://localhost:8080
```

1. **Security** — set the admin password first (or `SENKO_ADMIN_PASSWORD` in `.env`).
2. **LLM Settings** — gateway URL + API key, **Fetch models**, pick a default model.
3. **Tenants → New tenant**, then **Add target**: Scope, Exclude, Guard template, Run level, Goal, optional Target Authentication and Whitebox source folder.
4. **Start run** in **Mission (team)** mode (default) or **Classic**. Watch it on **Agent flow**, **Live agents**, **Grid**, **Traffic**; talk to Nexus on **Thunderline**.
5. **Findings** — set each finding's status (Open, Retest, Fixed, Accepted risk, False positive). Mark Retest and start a new run: Senko shows whether it was found again.
6. **Report / HTML / Markdown / CSV** buttons on the target (one target) or the tenant (every target of the client).

The API behind the UI is under `/api` (sign in with `POST /api/auth/login` when a password is set). Agents and guides for contributors: `AGENTS.md` in the repository.

---

## Reporting & next steps

Summarize findings by severity (critical/high/medium/low/info) and include the PoC evidence. To remediate and verify fixes, use the **fix-security-vulnerabilities-with-senko** skill. To wire scanning into CI/CD, use the **ci-security-scanning-with-senko** skill.

## Safety

Only scan targets the user owns or is authorized to test. Confirm authorization yourself if the target looks like third-party infrastructure, and keep the target's Scope and Exclude lists tight: Senko's scope guard blocks agent actions outside them.
