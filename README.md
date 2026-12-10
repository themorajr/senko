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
- Docker Compose deployment, with one container per run (in progress)
- Tenants, so each client's targets, runs and findings stay separate, each with its own dashboard
- Report export as HTML and Markdown (planned)

## Requirements

- Docker (running)
- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- An LLM provider key (OpenAI, Anthropic, Bedrock, Vertex, OpenRouter, or a local model via LiteLLM)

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

Data (SQLite database and run results) is stored in `./senko-data` (`--data-dir` or `SENKO_DATA_DIR`).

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

## License

Senko is licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

- Original work: Strix, Copyright 2025 OmniSecure Inc.
- Modifications: Senko, Copyright 2026 Kaolat — **Modified by Kaolat**

If you redistribute or build on Senko, you must keep both the Strix and the Kaolat
notices in LICENSE and NOTICE, as described in [NOTICE](NOTICE).

> Only test systems you own or are explicitly authorized to test.
