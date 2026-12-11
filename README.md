<div align="center">

# ⚡ Senko

**AI penetration testing for your clients' systems, in one web app.**

Modified by Kaolat · based on [Strix](https://github.com/usestrix/strix) (Apache-2.0)

<img src="docs/images/screenshot.png" alt="Senko tenant dashboard: open findings by severity, riskiest targets, findings per day and recent runs" width="900">

</div>

## What it does

Senko sends a team of AI agents to test a website, API or source code. They work inside an
isolated Docker sandbox with real security tools, prove what they find, and report back. You watch
everything live in the browser and get a report at the end.

- **A pentest team, not one bot.** Nexus leads, Cortex plans, Strikers test, and the Sentinel
  re-checks every finding with a safe proof of concept.
- **Clients and targets.** Keep each client's targets, findings and dashboards separate.
- **Stays in scope.** A scope guard blocks anything outside the hosts you allow.
- **Watch and steer.** See which agent did what, read their live log, and talk to them in
  Thunderline (they can ask you for an OTP or a decision).
- **Track findings.** Mark them open, fixed, accepted or false positive, retest, and export CSV
  or an HTML / Markdown report.
- **Any LLM.** OpenRouter, OpenAI, Anthropic or a local gateway, with a USD budget per run.

## Quick start

You need Docker and an LLM API key.

```bash
git clone https://github.com/themorajr/senko.git
cd senko
docker compose --profile build build
docker compose up -d
```

Open http://localhost:8080. The first screen asks for a setup token; get it with:

```bash
docker compose logs api
```

Then choose a password, add your LLM key under **LLM Settings**, create a client under
**Tenants**, add a target and press **Start run**.

To update later: `git pull`, then run the two `docker compose` commands again.

More detail (settings, run modes, reports, the CLI) is in [docs/](docs/usage/web-app.mdx).

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

- Original work: Strix, Copyright 2025 OmniSecure Inc.
- Modifications: Senko, Copyright 2026 Kaolat (**Modified by Kaolat**)

If you share or build on Senko, keep both notices in LICENSE and NOTICE.

> Only test systems you own or have written permission to test.
