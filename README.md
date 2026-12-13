<div align="center">

# ⚡ Senko

### An AI pentest team you can watch work.

Point Senko at a website, API or codebase. A team of AI agents maps it, attacks it inside an
isolated sandbox, proves what it finds, and hands you a report. You follow every step live in
the browser.

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-1fb6ff?style=flat-square)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-1fb6ff?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![Docker Compose](https://img.shields.io/badge/run%20with-docker%20compose-1fb6ff?style=flat-square&logo=docker&logoColor=white)](docker-compose.yml)
[![Any LLM](https://img.shields.io/badge/LLM-OpenRouter%20%C2%B7%20OpenAI%20%C2%B7%20Anthropic%20%C2%B7%20local-7df9ff?style=flat-square)](docs/llm-providers/overview.mdx)

[Quick start](#-quick-start) · [Features](#-what-you-get) · [How a run works](#-how-a-run-works) · [Docs](docs/usage/web-app.mdx)

<img src="docs/images/readme/live.gif" alt="A live run: the target overview, then the Agent flow graph of who spawned whom and what each agent found, then each agent's live log" width="960">

<sub>Modified by Kaolat · based on <a href="https://github.com/usestrix/strix">Strix</a> (Apache-2.0)</sub>

</div>

> [!CAUTION]
> **Authorized use only.** Senko attacks the systems you point it at. Use it only on systems you
> own or have written permission to test. You are responsible for how you use it, and the authors
> accept no liability for misuse or damage. Read the
> [Disclaimer and Acceptable Use Policy](ACCEPTABLE_USE.md) before your first run.

---

## 💡 Why Senko

[Strix](https://github.com/usestrix/strix) is a capable open-source AI pentest engine, but its
results are hard to work with. Each run's output sits in its own folder of logs and JSON files,
following what the agents did means digging through them, and turning the findings into a report
for a client is manual work.

Senko was built to fix that. It keeps the Strix engine and adds what was missing on top: a web
app to watch every run live, browse findings per client and target, and export a ready-to-share
report in one click.

## ✨ What you get

<table>
<tr>
<td width="50%" valign="top">

**🧠 A team, not a single bot**<br>
Nexus leads the mission, Cortex plans it, Strikers do the hands-on testing, and the Sentinel
re-checks every finding with a safe proof of concept before it counts.

**👀 Watch and steer, live**<br>
See which agent did what in the Agent flow graph, read each agent's log as it happens, and talk
to them in **Thunderline**. They can ask you for an OTP or a decision mid-run.

**🛡️ Stays in scope**<br>
A scope guard blocks every request outside the hosts you allow. Agents work in a Docker sandbox
with real security tools, and every HTTP request lands in the **Traffic** tab.

</td>
<td width="50%" valign="top">

**🏢 Built for client work**<br>
Tenants keep each client's targets, findings, dashboards and reports apart. Test windows pause
and resume runs at night.

**📋 Findings you can act on**<br>
Mark findings open, fixed, accepted or false positive, retest one with a click, attach recorded
traffic as evidence, and export CSV or an HTML / Markdown report.

**🔌 Any LLM, with a budget**<br>
OpenRouter, OpenAI, Anthropic or your own gateway. Save several profiles, add backups for
failover, and cap each run in USD.

</td>
</tr>
</table>

## 🚀 Quick start

You need Docker and an LLM API key.

```bash
git clone https://github.com/themorajr/senko.git
cd senko
docker compose --profile build build
docker compose up -d
```

Open **http://localhost:8080**. The first screen asks for a setup token; print it with:

```bash
docker compose logs api
```

Then:

1. Choose an admin password and accept the [Acceptable Use Policy](ACCEPTABLE_USE.md).
2. Add your LLM key under **LLM settings**.
3. Create a client under **Tenants**, add a target, and press **Start run**.

To update later: `git pull`, then run the two `docker compose` commands again.

## 🔍 How a run works

| Step | Who | What happens |
| --- | --- | --- |
| 1. Plan | **Nexus** + **Cortex** | Read the target, scope, goal and your notes, then queue tasks with their prerequisites. |
| 2. Test | **Strikers** | Each takes one task, works it in the sandbox, and writes facts and findings to the shared **Grid**. |
| 3. Prove | **Sentinel** | Replays every finding with a safe proof of concept: verified, unverified or false positive. |
| 4. Report | **Nexus** | Stops on the goal, the budget or the turn limit, and writes the final report. |

Prefer plain Strix behaviour (one root agent that spawns its own sub-agents)? Pick **Classic**
next to **Start run**. Whitebox
targets scan a source folder or uploaded ZIP, with or without a live URL.

More detail (settings, run modes, reports, the CLI) is in [docs/](docs/usage/web-app.mdx).

## 📜 License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).

- Original work: Strix, Copyright 2025 OmniSecure Inc.
- Modifications: Senko, Copyright 2026 Kaolat (**Modified by Kaolat**)

If you share or build on Senko, keep both notices in LICENSE and NOTICE.

## ⚖️ Disclaimer and acceptable use

Senko is for authorized security testing only: systems you own, or systems whose owner gave you
explicit written permission covering the targets, techniques and time window. Unauthorized
testing is illegal in most countries (in Thailand under the Computer-Related Crime Act B.E. 2550).

Senko is provided "as is", without warranty (Apache-2.0 sections 7 and 8). Its findings come from
AI agents and can be wrong or incomplete. The authors and contributors of Senko and Strix do not
endorse any use of it and are not liable for misuse, damage or data loss caused by anyone using
it. The web UI asks you to accept the policy once before the first run.

Full text: [ACCEPTABLE_USE.md](ACCEPTABLE_USE.md).
