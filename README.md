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

- A web UI (lightning blue on black) to create projects, watch runs live, and browse past runs
- No email verification, no cloud upsell, and no telemetry to third parties
- An API and Docker Compose deployment, with one container per run (in progress)
- Tenants, so each customer's targets and runs stay separate (in progress)

## Requirements

- Docker (running)
- Python 3.12+ and [uv](https://docs.astral.sh/uv/)
- An LLM provider key (OpenAI, Anthropic, Bedrock, Vertex, OpenRouter, or a local model via LiteLLM)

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
