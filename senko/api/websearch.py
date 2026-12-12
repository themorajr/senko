"""Web search for the agents: which provider the engine's ``web_search`` tool uses.

Setting ``web_search`` = {provider, api_key (write-only), profile_id, model,
max_results, searxng_url}. Providers:

- ``searxng`` (default, free): the private SearXNG service from docker-compose
  (``searxng_url``, else env ``SENKO_SEARXNG_URL``). Without one it falls back to
  ``auto``.
- ``auto``: the run's own LLM key when its profile is OpenRouter (OpenRouter's
  ``web`` plugin); otherwise off unless the engine has EXA/PERPLEXITY keys in env.
- ``openrouter``: an OpenRouter key: the one typed here, else the key of the LLM
  profile picked here, else the run's own OpenRouter profile.
- ``exa`` / ``perplexity``: that service's key, typed here.
- ``off``: the tool answers that search is off.
"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlparse

from senko.api.llm import api_style


SETTING_KEY = "web_search"
PROVIDERS = ("searxng", "auto", "openrouter", "exa", "perplexity", "off")
SEARXNG_ENV = "SENKO_SEARXNG_URL"
DEFAULT: dict[str, Any] = {
    "provider": "searxng",
    "searxng_url": "",
    "api_key": "",
    "profile_id": "",
    "model": "",
    "max_results": 5,
}
MAX_RESULTS = 20


def load(stored: dict[str, Any] | None) -> dict[str, Any]:
    return {**DEFAULT, **(stored or {})}


def searxng_url(data: dict[str, Any]) -> str:
    """The SearXNG base URL: the setting, else the server's env (compose service)."""
    return str(data.get("searxng_url") or os.environ.get(SEARXNG_ENV) or "").strip().rstrip("/")


def clean_url(value: str) -> str:
    url = value.strip().rstrip("/")
    if url and (urlparse(url).scheme not in ("http", "https") or not urlparse(url).hostname):
        raise ValueError("SearXNG URL must look like http://searxng:8080")
    return url


def public(stored: dict[str, Any] | None) -> dict[str, Any]:
    """For the browser: the key never leaves the server."""
    data = load(stored)
    key = str(data.pop("api_key") or "")
    data["api_key_set"] = bool(key)
    data["api_key_hint"] = f"…{key[-4:]}" if len(key) >= 8 else ""
    data["searxng_default"] = os.environ.get(SEARXNG_ENV, "").strip()
    return data


def merge(
    current: dict[str, Any] | None, update: dict[str, Any], *, api_key: str | None, clear: bool
) -> dict[str, Any]:
    """The setting after a PUT: an empty key keeps the stored one."""
    data = load(current)
    provider = str(update.get("provider") or "searxng")
    if provider not in PROVIDERS:
        raise ValueError(f"provider must be one of {', '.join(PROVIDERS)}")
    old_provider = data["provider"]
    data.update(
        provider=provider,
        profile_id=str(update.get("profile_id") or ""),
        model=str(update.get("model") or "").strip(),
        max_results=max(1, min(int(update.get("max_results") or 5), MAX_RESULTS)),
        searxng_url=clean_url(str(update.get("searxng_url") or "")),
    )
    if clear or (provider != old_provider and not api_key):
        # A key belongs to one service: switching provider drops it.
        data["api_key"] = ""
    if api_key:
        data["api_key"] = api_key.strip()
    return data


def engine_env(  # noqa: PLR0911 - one return per provider case
    stored: dict[str, Any] | None,
    run_openrouter: bool,
    profile_of: Any,
) -> dict[str, str]:
    """Engine env for one run. ``profile_of(id)`` returns a saved LLM profile or None.

    ``run_openrouter``: the run's own LLM goes through OpenRouter (its key can search).
    """
    data = load(stored)
    provider = str(data["provider"])
    max_results = str(data["max_results"])
    if provider == "off":
        return {"STRIX_WEB_SEARCH_PROVIDER": "off"}
    if provider == "searxng":
        url = searxng_url(data)
        if url:
            return {
                "STRIX_WEB_SEARCH_PROVIDER": "searxng",
                SEARXNG_ENV: url,
                "SENKO_WEB_SEARCH_MAX_RESULTS": max_results,
            }
        provider = "auto"  # no SearXNG (e.g. senko serve without Docker)
    if provider in ("exa", "perplexity"):
        if not data["api_key"]:
            return {"STRIX_WEB_SEARCH_PROVIDER": "off"}
        name = "EXA_API_KEY" if provider == "exa" else "PERPLEXITY_API_KEY"
        return {"STRIX_WEB_SEARCH_PROVIDER": provider, name: str(data["api_key"])}
    env: dict[str, str] = {"SENKO_WEB_SEARCH_MAX_RESULTS": max_results}
    if data["model"]:
        env["SENKO_WEB_SEARCH_MODEL"] = str(data["model"])
    if provider == "auto":
        # The engine uses the run's own OpenRouter key and model (if any).
        return env
    env["STRIX_WEB_SEARCH_PROVIDER"] = "openrouter"
    source = profile_of(data["profile_id"]) if data["profile_id"] else None
    if data["api_key"]:
        env["SENKO_WEB_SEARCH_KEY"] = str(data["api_key"])
    elif source is not None and source.get("api_key"):
        env["SENKO_WEB_SEARCH_KEY"] = str(source["api_key"])
        if api_style(source) == "openrouter" and source.get("gateway_url"):
            env["SENKO_WEB_SEARCH_BASE"] = str(source["gateway_url"])
        if not data["model"] and source.get("default_model"):
            env["SENKO_WEB_SEARCH_MODEL"] = str(source["default_model"])
    elif not run_openrouter:
        # Nothing to search with: say so instead of a failing call every time.
        return {"STRIX_WEB_SEARCH_PROVIDER": "off"}
    return env
