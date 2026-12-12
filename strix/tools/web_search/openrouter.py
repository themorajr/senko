"""Senko: web search through an OpenRouter key (the ``web`` plugin).

The operator usually already has an OpenRouter key for the agents' LLM, so web
search needs no extra account: one chat completion with OpenRouter's ``web``
plugin searches (Exa by default) and a model writes a cited answer. Pricing is
OpenRouter's search fee (about $0.005-0.01 per search) plus the model's tokens.
On the OpenRouter LLM route the cost joins the run's budget.
"""

from __future__ import annotations

import os
from typing import Any

import requests

from strix.config import load_settings
from strix.report.state import get_global_report_state


DEFAULT_BASE = "https://openrouter.ai/api/v1"
_MAX_TOKENS = 4000
_TIMEOUT = 300


def search_settings() -> dict[str, Any] | None:
    """Key, base URL, model and result count, or None when not configured."""
    settings = load_settings()
    integrations = settings.integrations
    key = integrations.openrouter_search_key or ""
    base = integrations.openrouter_search_base or ""
    model = integrations.openrouter_search_model or ""
    llm_model = settings.llm.model or ""
    if not key and llm_model.startswith("openrouter/"):
        # Same key and gateway as the agents' own LLM.
        key = settings.llm.api_key or ""
        base = base or settings.llm.api_base or ""
    if not model and llm_model.startswith("openrouter/"):
        model = llm_model.removeprefix("openrouter/")
    if not key or not model:
        return None
    return {
        "key": key,
        "base": (base or DEFAULT_BASE).rstrip("/"),
        "model": model,
        "max_results": integrations.web_search_max_results,
    }


def _sources(message: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    seen: set[str] = set()
    for item in message.get("annotations") or []:
        cite = item.get("url_citation") if isinstance(item, dict) else None
        if not isinstance(cite, dict):
            continue
        url = str(cite.get("url") or "")
        if not url or url in seen:
            continue
        seen.add(url)
        lines.append(f"- {cite.get('title') or url}: {url}")
    return lines


def _record_cost(body: dict[str, Any]) -> None:
    """Add the search's OpenRouter cost to the run (only on the OpenRouter route)."""
    if not (os.environ.get("STRIX_LLM") or "").startswith("openrouter/"):
        return
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    cost = usage.get("cost") if isinstance(usage, dict) else None
    state = get_global_report_state()
    if state is not None and isinstance(cost, int | float) and cost > 0:
        state.record_observed_llm_cost(float(cost))


def openrouter_content(config: dict[str, Any], system_prompt: str, query: str) -> str:
    """One OpenRouter chat completion with the web plugin; answer + source list."""
    payload: dict[str, Any] = {
        "model": config["model"],
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": query},
        ],
        "plugins": [{"id": "web", "max_results": int(config["max_results"])}],
        "max_tokens": _MAX_TOKENS,
        "reasoning": {"effort": "low"},
        "usage": {"include": True},
    }
    headers = {
        "Authorization": f"Bearer {config['key']}",
        "Content-Type": "application/json",
        "X-Title": "Senko",
    }
    with requests.post(
        f"{config['base']}/chat/completions", headers=headers, json=payload, timeout=_TIMEOUT
    ) as response:
        response.raise_for_status()
        body: dict[str, Any] = response.json()
    _record_cost(body)
    message = body["choices"][0]["message"]
    text = str(message.get("content") or "").strip()
    if not text:
        raise ValueError("OpenRouter returned an empty answer")
    sources = _sources(message)
    if sources:
        text += "\n\nSources:\n" + "\n".join(sources)
    return text
