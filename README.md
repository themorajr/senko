<div align="center">

# ⚡ Senko

### AI penetration testing platform — a web mask over an autonomous multi-agent pentest engine

**Modified by Kaolat** · based on [Strix](https://github.com/usestrix/strix) (Apache-2.0)

</div>

---

## What is Senko

Senko runs teams of autonomous AI pentest agents against your targets. Each agent
works inside an isolated Kali Linux Docker sandbox, validates findings with real
proofs-of-concept, and writes a report you can browse live in the Senko web UI.

Senko keeps the Strix engine underneath and adds:

- A web UI (lightning blue on black): tenants (clients), their targets, dashboards and findings
- No email verification, no cloud upsell, and no telemetry to third parties
- A Senko API and web app: targets with Scope / Exclude / Guard template / Run level / Model, and an LLM Settings page
- A scope guard that blocks agent actions against hosts outside Scope or inside Exclude
- An LLM budget in USD per target or per run (0 = unlimited), with the spend shown per run
- OpenRouter as a first-class gateway: provider routing (`provider.only`, no fallbacks) per LLM profile, `reasoning.effort` from the thinking level, and each turn's `reasoning_details` sent back unmodified so reasoning and prompt caching carry across tool calls
- Docker Compose deployment, with one container per run
- Whitebox targets: a URL plus its source-code folder (picked with a Browse button), tested with the engine's source-aware scan
- A live view of every run on port 8080 (no viewer key): an agent-flow graph of which agent did what and who picked up the work next, each agent's live transcript, and steering of running agents
- Tenants, so each client's targets, runs and findings stay separate, each with its own dashboard
- Finding status per target (open, retest, fixed, accepted risk, false positive) that carries across runs, with a "still found / not found again" result after a retest, and CSV export per target or tenant
- Report export as HTML and Markdown, per target and per tenant (severity summary, findings, write-ups, run history)
- A Traffic tab: every HTTP request the agents sent through the sandbox proxy, filterable, with out-of-scope requests marked red and the raw request/response on click
- An admin password for the web UI (set on first start with the setup token from the server log, or with `SENKO_ADMIN_PASSWORD`)

## Requirements

- Docker (running)
- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- An LLM provider key (OpenAI, Anthropic, Bedrock, Vertex, OpenRouter, or a local model via LiteLLM)

## Quick start (Docker)

Runs the API and web UI in a container, and every scan in its own container.

```bash
docker compose --profile build build   # build the api, worker and sandbox images
docker compose up -d                   # http://localhost:8080 (the db and api containers run)
docker compose ps                      # db and api show "healthy" once they answer
docker compose logs -f api             # API log
docker compose down                    # stop (data stays in the senko-data and senko-pg volumes)
```

After `git pull`, run the same two commands again: the build step rebuilds the worker
image too, which carries the engine. (`docker compose up -d --build` alone rebuilds only
the api image.)

| Image | What it does |
|---|---|
| `postgres:17-alpine` (`db`) | The database (volume `senko-pg`, not published on the host). Set `SENKO_DB_PASSWORD` in `.env` before the first start to change the default password. |
| `senko-api` | API + web UI on port 8080. Starts one worker container per run (or per Blackboard task) through the Docker socket. |
| `senko-worker` | Runs one scan (`senko-run-<run id>`), writes results to the shared `senko-data` volume, then exits and is removed. |
| `senko-sandbox` | The tool sandbox each worker starts (nmap, httpx, browser, proxy, ...). By default the upstream Strix sandbox under the Senko name; build it from source with `docker build -f containers/Dockerfile -t senko-sandbox:latest .` |

A worker and its sandbox talk over the `senko-runs` network. When a run ends or is stopped,
Senko removes the worker and any sandbox it left behind. Runs keep going if the API
container restarts.

- **LLM gateway on the same machine:** `localhost` inside a container is the container itself.
  Enter `http://host.docker.internal:<port>` as the gateway URL. (Senko also rewrites
  `localhost` to that address for run containers.)
- **Port:** bound to `127.0.0.1:8080`. Set `SENKO_BIND=0.0.0.0` (and `SENKO_PORT`) in `.env`
  to open it on your network. Whoever reaches the API can start containers on this host,
  so only do that behind your own access control.
- **Whitebox [Source-Code Scanning]:** tick it on a target and pick the code folder with
  **Browse**, or upload a ZIP or a whole folder from the same dialog. Uploads are stored as
  `sources/<client>/<name>` next to `docker-compose.yml`, and any folder there can be
  downloaded back as a ZIP. To keep the code somewhere else, set it in `.env`, for example
  `SENKO_SOURCES=C:\Users\me\code` on Windows (Docker Desktop) or
  `SENKO_SOURCES=/home/me/code` on Linux, then `docker compose up -d`. Leave **Target** empty
  for a code-only scan. Each run mounts only its target's folder into the run container and
  the tool sandbox (`/workspace/<folder>`), read-only unless you untick **Read-only**.
  Upload limits: `SENKO_UPLOAD_MAX_MB` (default 2048 MB unpacked) and
  `SENKO_UPLOAD_MAX_FILES` (default 100000). Without Docker (`senko serve`), the folder is
  `<data dir>/sources`, or `SENKO_SOURCES_DIR` if set.
- **Limits per run (optional, in `.env`):** `SENKO_WORKER_MEM_LIMIT`, `SENKO_WORKER_CPUS`,
  `STRIX_SANDBOX_MEM_LIMIT`, `STRIX_SANDBOX_CPUS`.
- **Without Compose:** `SENKO_LAUNCHER=docker uv run senko serve` uses the same launcher from
  the host (images `SENKO_WORKER_IMAGE` / `SENKO_SANDBOX_IMAGE`, network `SENKO_RUN_NETWORK`,
  data volume `SENKO_DATA_VOLUME`). Without `SENKO_LAUNCHER`, runs start as local processes.

## Quick start (web UI)

```bash
uv sync
uv run senko serve            # http://127.0.0.1:8080  (use --host 0.0.0.0 to expose)
```

1. Open **LLM Settings**, enter your gateway URL and API key, press **Fetch models**, pick a default model and save.
2. Open **Tenants → New tenant** and add your client (for example "Kaolat Inc").
3. In the tenant, open **Targets → Add target**. Enter one target (URL, domain or IP), or paste an
   instruction with the headings `Target:`, `Exclude:`, `Guard:`, `Run level:`, `Goal:` and `Model:`
   and press *Check and fill the form*. Tick **Bulk** to put several assets in one target
   (not recommended: they share one run and one budget).
4. Press **Add and start run**. Stop a run at any time from the target page.
5. The tenant **Dashboard** shows open findings by severity, the riskiest targets, findings per day and
   recent runs. Click a target to see its findings in full (impact, PoC, remediation) and its run history.

| Run level | Turns per agent (`--max-turns`) |
|---|---|
| Low | 150 |
| Medium | 250 |
| High | 500 |
| X-High | Runs until the Goal is met or you press Stop |

| Guard template | Allowed |
|---|---|
| Strict | Only the exact hosts in Scope |
| Domain + subdomains | Scope hosts and their subdomains |
| Network (CIDR) | Domain + subdomains, plus IPs inside Scope CIDR ranges |
| Exclude only | Everything except the Exclude list |

The Exclude list always wins. A URL with a path (for example `https://app.example.com/billing`) excludes that path only.

### Run modes

Pick the mode next to **Start run**:

- **Mission (Nexus → Cortex → Strikers)** (default): one long Strix session with a fixed team.
  The root agent is **Nexus**: it reads the target's Notes as orders, takes your Thunderline
  messages, decides the hard calls and writes the final report; it does no hands-on testing.
  Nexus starts exactly one **Cortex** (the planner), which plans and spawns the **Strikers** (the
  workers) like classic Strix does (at most the target's **Strikers at once**, default 3;
  Strikers cannot spawn agents). Agents share facts, leads and search through the run's
  **Grid** (the shared blackboard) and can message each other. When Cortex's context fills up it
  writes a handover memo and Nexus starts the next Cortex from it; the old one stays in Agent
  flow for review. Live agents shows each agent's role.
  **Pause / Resume** (Runs tab) stops the engine but keeps the session; Resume continues where
  it stopped. A target's **Test window** (e.g. 23:00-03:00 in your time zone) pauses its run when
  the window closes and resumes it when it opens; a run started outside the window waits for it.
  With a USD budget, Nexus logs checkpoints at 25/50/75/90% and tells the team. When a mission
  stops at its turn or budget limit before Nexus finished, a popup asks whether to extend it
  (more turns, budget +50%) or finish; no answer in 10 minutes = finish.
  Every filed finding goes to a **Sentinel** (the verifier): Senko tells Nexus, which starts one
  Sentinel at a time to reproduce it independently with a Safe PoC and mark it verified, false
  positive or inconclusive (badges on the Findings tab; false positives are not counted in the
  posture).
  The **Assets** tab maps what the agents recorded on the target (hosts, endpoints, parameters,
  technologies, findings per endpoint), limited to the target's Scope: other hosts,
  subdomains and Excluded paths are left out and only counted.

  | Shown as | Role | Internal name (code, API, database, engine agent names) |
  |---|---|---|
  | Nexus | leads the mission, talks to you, writes the report | `main` (root agent) |
  | Cortex | plans and runs the Strikers | `planner` (agents named `Planner…`) |
  | Striker | hands-on testing, one job each | `worker` |
  | Sentinel | reproduces each finding with a Safe PoC | `verifier` (agents named `Verifier…`) |
  | Grid | the shared board of facts, leads and findings | `board` / blackboard |
  | Relay | a worker's hand-back of its results | `handoff` |

- **Classic (Strix)**: one Strix root agent plans the test and spawns sub-agents itself.
- **Blackboard (retired)**: the STEP 7A/7B board of tasks (one Strix worker process per task,
  an external LLM planner). New runs can no longer use it (`SENKO_LEGACY_BLACKBOARD=1` re-enables
  it for tests); existing blackboard runs, their Board and their final report stay viewable.

The **Coverage** tab shows what the team tested and what is still open, from Strix's coverage
ledger: each agent records a surface (endpoint, form, cookie), the risk it tested and how it
closed (finding reported, no issue found, ruled out, not applicable, or still open with the
reason). It updates live during a run and shows the final record with any gaps afterwards.
The **Runs** tab starts with **Compare runs**: finished runs of the target side by side
(duration, cost, findings, verified findings, surfaces reviewed, endpoints, items still open, and
an average per mode). Endpoints = distinct in-scope paths named in coverage rows and findings, plus,
for Mission runs, the endpoints mapped on the Grid. Mission agents record coverage like Classic ones
(required in their role prompts since v0.7.8), for benchmarks such as a Mission run against a Classic run on testfire.
In a mission run, Agent flow colours each agent by role (Nexus, Cortex, Striker, Sentinel).

Data: with Docker Compose, a PostgreSQL database (service `db`, volume `senko-pg`); on the first
start an existing SQLite `senko.db` is copied in once and kept as `senko.db.migrated`. Without
`SENKO_DATABASE_URL`, `senko serve` keeps a SQLite file. Run results are stored in `./senko-data`
(`--data-dir` or `SENKO_DATA_DIR`).

> Senko has no login yet. Keep it on `127.0.0.1` or behind your own access control until tenants and auth land.

## Quick start (CLI)

```bash
uv sync
export STRIX_LLM="openai/gpt-5"        # any LiteLLM model id
export LLM_API_KEY="your-api-key"

uv run senko --target https://your-app.example.com
uv run senko view                         # open the web viewer for the latest run
```

Results are written to `./strix_runs/<run-name>/`.

## Configuration

Engine settings still use the upstream `STRIX_*` environment variable names so that
upstream updates merge cleanly. Common ones:

| Variable | Purpose |
|---|---|
| `STRIX_LLM` | Model id (LiteLLM format) |
| `LLM_API_KEY` / `LLM_API_BASE` | Provider key and optional base URL |
| `STRIX_IMAGE` | Sandbox image (default: upstream `strix-sandbox`) |
| `STRIX_TELEMETRY` | Off by default in Senko |
| `SENKO_ADMIN_PASSWORD` | Web UI admin password (overrides the one set on the Security page) |
| `SENKO_SESSION_HOURS` | How long a web UI sign-in lasts (default 12) |
| `SENKO_ALLOW_NO_PASSWORD` | `1` lets the web UI run without a password (local development only) |

## License

Senko is licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

- Original work: Strix, Copyright 2025 OmniSecure Inc.
- Modifications: Senko, Copyright 2026 Kaolat — **Modified by Kaolat**

If you redistribute or build on Senko, you must keep both the Strix and the Kaolat
notices in LICENSE and NOTICE, as described in [NOTICE](NOTICE).

> Only test systems you own or are explicitly authorized to test.
