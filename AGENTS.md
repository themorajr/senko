# Senko — Agent Guide

Senko is an AI penetration testing platform: a web UI and API on top of a modified
Strix engine (Apache-2.0, Modified by Kaolat). This file is for AI coding agents that
contribute to this repository.

## Layout

- `senko/api` — Senko API (FastAPI + PostgreSQL, or SQLite without `SENKO_DATABASE_URL`;
  `database.py`): LLM settings, tenants, targets, runs, the Blackboard of blackboard-mode runs
  (`board.py`: tasks, handoffs, facts, findings, searchable worker logs) and its dispatcher
  (`mission.py`: one Strix worker per task; `brain.py`: LLM Planner (fresh session per wake) and Main checkpoints, decisions to the operator, final report; `SENKO_PLANNER=rules` = no LLM), dashboards (`insights.py`), coverage tab + run comparison (`coverage.py`, reads Strix's coverage ledger), agent-flow graph and live view (`flow.py`), run launcher, Discord
  webhook alerts (`notify.py`: new Critical findings, finished/failed runs; webhook URL is write-only).
- STEP 8-10: finding register + status per target (`findings.py`, table `finding_states`, key =
  fingerprint, see v0.9.0e), CSV export (formula-injection safe), admin password +
  signed session cookie (`admin.py`, `SENKO_ADMIN_PASSWORD`, `SENKO_SESSION_HOURS`; locked until the
  first password, set with the setup token from the log; `SENKO_ALLOW_NO_PASSWORD=1` = open; /api/health,
  /api/auth/* and /api/worker/* stay open), Traffic tab (`traffic.py` reads `traffic.jsonl` +
  `traffic_raw.jsonl` that `strix/core/traffic_log.py` copies from the sandbox's Caido history when
  `SENKO_TRAFFIC=1`), reports (`report.py`: Markdown source, HTML via markdown-it with html off).
- Tool library (v0.9.0): `senko/api/toolbox.py` (tables `agent_tools` + `agent_tool_versions`, one
  library for all targets, origin target kept) + engine `strix/tools/blackboard/library.py`
  (`list_tools`, `view_tool`, `save_tool`, `run_tool`; runs only in the sandbox session; scope guard
  `check_code` + action approvals). UI: Target tab Tools (`ToolsPanel.tsx`).
- On-demand Sentinel (v0.9.0a): the Grid's Verify button (`POST /api/runs/{id}/board/findings/{fid}/verify`)
  starts a run with mode `verify` (`runs.parent_run_id`, `runs.verify_finding_id`; schema v14) that waits
  in a queue while another run is busy on the target. `senko/api/verify.py` writes its brief (the finding,
  the filed report, the original agent's task, tool calls and Relay, Grid facts, traffic); the engine
  (`strix/tools/blackboard/sentinel.py`, `SENKO_VERIFY=1`) runs one Sentinel that ends with
  `sentinel_verdict`. The verdict lands on the finding (`bb_findings.verdict`: verified / unverified /
  false_positive) through a `verify` task on the parent run's Grid; reports it files join the parent run's
  findings as `<verify run id>:<report id>`. The Findings tab gets the same Verify button (`finding.sentinel`
  link from `GET /api/targets/{id}/findings`, v0.9.0b).
- Web search, budget prompt, small models, guard templates (v0.9.1): `senko/api/websearch.py`
  (setting `web_search`: searxng (default, compose service `searxng`, `SENKO_SEARXNG_URL`,
  `containers/searxng/settings.yml`) / auto = the run's OpenRouter key / openrouter / exa / perplexity /
  off -> engine env; engine `strix/tools/web_search/searxng.py` and `openrouter.py`).
  Classic + mission runs with a budget get `SENKO_BUDGET_ASK=1` (engine warns only from 95%,
  sub-agent reserve 97%); the API pauses the run at 90% (`pause_reason` budget) and asks the
  operator (decision kind `budget`, preset or typed amount, or wrap up = resume with a note).
  LLM profile `small_model` -> `SENKO_SMALL_MODEL=1`: `strix/tools/blackboard/handoff.py` nudges a
  nearly full sub-agent (execution.py `on_context_fill` hook) to `hand_off_task`: renamed
  "<name> #1", its parent spawns "<name> #2" from the notes. `senko/api/guards.py`: saved guard
  templates (setting `guard_templates`) copied into the target form.
- Striker pool (v0.9.0d, schema v15): in mission runs with `spawn_mode` pool (target default) Cortex
  queues Grid tasks (`queue_tasks`, at most 4 per call) instead of `create_agent`; the engine dispatcher
  (`strix/tools/blackboard/pool.py`, hooked through `MissionPolicy.attach`) claims ready tasks
  (`senko/api/pool.py`: prerequisites, dedup, host lease for mutating tasks, heartbeats, requeue of stale
  claims) and spawns one Striker per task with a turn/time cap (`targets.striker_turns`/`striker_minutes`),
  writes its Relay, wakes Cortex with a debounced digest, and stops looping Strikers (loop guard -> popup).
- Finding evidence (v0.9.0e, schema v16): `strix/tools/blackboard/evidence.py` snapshots the proxy
  requests named by report `http_exchange_ids`, Sentinel/Verifier `traffic_refs` and `attach_evidence`
  into `<run dir>/evidence/` (SHA-256 named blobs + index.jsonl); `senko/api/evidence.py` copies them into
  table `finding_evidence` and `<data>/evidence/` (kept after traffic or run deletion). A verified verdict
  needs traffic refs. Finding key (`findings.finding_key`) = weakness class (CWE mapped to keyword
  classes) + host + route + parameter; the STEP 8 title key stays as `legacy_key` for saved statuses.
- Agent safety (v0.9.0f, schema v17): `strix/core/framing.py` wraps every tool result in nonce markers in
  the model-input filter (execution.py `_with_tool_framing`, rule appended to the instructions;
  `SENKO_TOOL_FRAMING=0` = off). `scope_guard.canonical_host` reads alternate IP forms, trailing dots
  and nip.io-style names; network-command arguments are read without a scheme; named hosts are
  resolved before an action (`SENKO_GUARD_RESOLVE=0` = no lookup). Target `noise` (quiet / balanced /
  aggressive, also in guard templates) -> guard config + scope prompt (Quiet blocks the loudest tools).
  `senko/api/secretbox.py`: AES-GCM sealing of secret settings and `targets.auth` (key `SENKO_SECRET_KEY`
  or `<data>/secret.key`). `senko/api/hostcheck.py`: Host allow-list (`SENKO_ALLOWED_HOSTS`) and
  cross-site write refusal; runs are masked in every run/finding response (URL-encoded and base64 too).
- Team tools (v0.9.0g, schema v18): Cortex keeps a hypothesis ledger (`bb_hypotheses`, `board.py`;
  engine `strix/tools/blackboard/hypotheses.py`: `record_hypotheses`, `close_hypothesis` (needs a
  reason), `list_hypotheses`); `Pool.queue` refuses a task that re-tests a refuted/abandoned hypothesis
  unless it carries `new_evidence` (then the hypothesis reopens). Striker briefs are scoped to the task's
  host; a finished Striker's transcript is indexed as a Grid artifact so `search_blackboard` finds it.
  `strix/tools/blackboard/scan_import.py`: `import_scan` turns nmap XML / nuclei / httpx / ffuf output
  into facts and leads with no model call (defusedxml); the Grid's Import scan button uses the same
  parser (`POST /api/runs/{id}/board/import`). `strix/tools/blackboard/identity.py`: `diff_identity`
  replays one proxy request as 2-4 identities (captured credentials stripped) and compares status,
  body similarity and JSON fields (IDOR/BOLA). Skill names already reach the system prompt upstream.
- Resilience (v0.9.0h, schema v19): target `llm_fallbacks` (up to 3 backup LLM profiles) ->
  `SENKO_LLM_FAILOVER` (`llm.failover_env`); engine `strix/llm/failover.py` wraps the run's main model
  (`StrixProvider.get_model`) in a circuit breaker shared by all agents: an account failure (402 / quota /
  401 / 403) switches at once (15 min), 3 transient failures in a row switch for 5 min, then the main
  model is tried again. Pool Strikers that die on a provider error are requeued with backoff (v0.9.0d).
  Retest: `POST /api/targets/{id}/findings/{fkey}/retest` starts a verify-mode run with
  `verify_finding_id` = `retest:<fkey>` (`verify.retest_brief`: report + saved evidence); the engine
  (`SENKO_RETEST=1`) ends with `retest_verdict` -> `POST /api/worker/{task}/retest` sets the finding's
  status (still_present -> open, fixed -> fixed, inconclusive -> stays retest) and its traffic refs
  become the finding's evidence.
- Measuring (v0.9.0i): `senko/api/outcome.py` adds outcome numbers to Compare runs (findings by status,
  with saved evidence, cost per finding, agents, tool calls / failed, loops stopped; events read once per
  finished run). `senko/api/wstg.py` + `senko/api/data/wstg.json` (OWASP WSTG test list, CC BY-SA 4.0, see
  `data/WSTG-NOTICE.md` and NOTICE): `GET /api/runs/{id}/wstg` places a run's coverage ledger and findings
  on the WSTG tests by keywords (finding / reviewed / not seen) and lists the findings' CWEs (Coverage tab).
  `scripts/benchmark.py run tasks.json` runs black-box tasks (URL + description + flags) through the API
  and writes JSON + Markdown; `compare before.json after.json` diffs two runs of it.
- Acceptable use: `ACCEPTABLE_USE.md` (Disclaimer + AUP). `senko/api/terms.py`: setting `aup` (version, time,
  client address), `GET /api/aup`, `POST /api/aup/accept`; run, Sentinel and retest starts return 403 until the
  current `AUP_VERSION` is accepted (or `SENKO_AUP_ACCEPTED=1`); each run's workdir gets `aup.json`. UI `Aup.tsx`
  (one-time gate after sign-in, side-menu dialog, notes on sign-in and new-target). Reports end with a Disclaimer
  section. Raise `AUP_VERSION` when the policy changes in a way that matters.
- Test connection buttons: `senko/api/conntest.py`. `POST /api/llm/ping` (LLM settings; unsaved form values, a
  stored key only for its own gateway) runs `strix/llm/ping.py`, the engine's model route, in the worker image.
  `POST /api/targets/test` (target form) runs `senko/api/target_probe.py` (standard library only, sent as
  `python3 -c`) in the sandbox image on the sandbox network: DNS, port, page, browser picture; no LLM. Both use
  `DockerLauncher.run_check` (throwaway container, no volumes, no socket) or a child process without Docker.
  UI `ConnectionTest.tsx`.
- Changed-files whitebox runs (v0.9.1, schema v21: `runs.source_scope`, `runs.baseline_run_id`):
  `senko/api/source_changes.py`. Every classic / mission whitebox run saves `source_manifest.json` (content hash per
  file) in its workdir; `POST /api/targets/{id}/runs` with `source_scope: "changed"` compares with the newest completed
  run (`GET /api/targets/{id}/source-changes` = preview), adds a "Review scope: changed files only" section to
  `instruction.md` and the mission charter, and puts the full list in the sandbox (`--workspace-file`,
  `/workspace/senko/source_changes.json`). Such a run does not repeat known findings, so `insights.current_run` adds the
  kept ones (each with its own `run_id`) and `findings.register` never reads its silence as "not reproduced".
  Skills `custom/variant_search` and `custom/security_fix_history` are named by `coordination/source_aware_whitebox`.
- Display names (STEP 7E): `senko/api/names.py` + `senko/web/frontend/src/roles.ts` map the internal
  roles main/planner/worker/verifier, board and handoff to Nexus/Cortex/Striker/Sentinel, Grid and
  Relay. Only UI, logs and reports use them; keep internal names in code, the DB and engine prompts' tool calls.
- `senko/web/frontend` — Senko web app source (React + Vite + Tailwind). Build output is
  committed at `senko/web/static` and served by `senko serve`.
- `strix/` — the pentest engine (kept under its upstream module name so upstream fixes merge
  cleanly). Notable Senko changes:
  - `strix/core/operator_inbox.py` — headless runs poll `<run dir>/.state/inbox/` for operator
    instructions from the Senko API and hand them to `AgentCoordinator.steer`.
  - `strix/core/scope_guard.py` — blocks tool actions outside Scope / inside Exclude
    (configured per run through `SENKO_GUARD` or `SENKO_GUARD_FILE`).
  - `strix/agents/prompts/scope.jinja` — hard-boundary scope prompt when a guard is set.
  - `strix/skills/__init__.py` — `STRIX_DISABLED_SKILLS` (comma-separated `category/name`)
    hides skills switched off on Senko's Skills page; custom skills come from
    `<data>/skills` through `STRIX_SKILLS_DIR` (`senko/api/skills.py`). Both apply to every run.
  - `strix/interface/viewer` — run viewer without email verification, upsell or analytics.
  - `strix/tools/blackboard/mission.py` — mission mode (`SENKO_MISSION=1`, STEP 7B-2): one
    session, root = Main (coordination tools only), one Planner, at most
    `SENKO_MISSION_WORKERS` workers (no spawning). `MissionPolicy` is passed to
    `run_strix_scan(agent_policy=...)`: `wrap_factory` (role per child), `before_spawn` (limits,
    role prompts + charter from `SENKO_MISSION_CHARTER_FILE`), `on_compacted` (execution.py hook;
    tells a compacted Planner to `handover_planner`).
  - `strix/tools/blackboard/` — worker mode: with `SENKO_BLACKBOARD_URL`/`_TOKEN` set, the engine
    runs one Blackboard task (root prompted as a hands-on agent via `run_strix_scan(root_as_worker=True)`,
    no spawn tools, `finish_task` writes the handoff; tools `record_facts`, `record_lead`,
    `search_blackboard`). Hooked in `strix/interface/cli.py`.
- `containers/` — sandbox image (Kali) used for each run; `containers/sandbox.Dockerfile` names it
  `senko-sandbox`.
- `Dockerfile` (targets `api`, `worker`) + `docker-compose.yml` — Docker deployment.
  `senko/api/docker_launcher.py` starts one worker container per run (`SENKO_LAUNCHER=docker`).

## Working on it

- Python 3.12+, managed with `uv`. `uv sync`, then `uv run senko serve` for the web UI or
  `uv run senko -n --target <target>` for a headless engine run.
- Checks: `uv run ruff check .`, `uv run ruff format --check .`, `uv run mypy strix/ senko/`,
  `uv run bandit -r strix/ senko/ -c pyproject.toml`, `uv run pytest -q`.
- Web app: `cd senko/web/frontend && npm install && npm run build` (writes `senko/web/static`).
- Engine settings keep the upstream `STRIX_*` environment variable names.
- Keep the LICENSE and NOTICE attributions for both Strix (OmniSecure Inc.) and Kaolat.
- Only test targets you are authorized to test.
