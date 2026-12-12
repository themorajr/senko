"""LLM gateway settings and model discovery."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

import requests


if TYPE_CHECKING:
    from strix.config.settings import ReasoningEffort


THINKING_LEVELS: tuple[ReasoningEffort, ...] = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)

# How the gateway expects to be called. "openai" covers any OpenAI-compatible
# gateway (LiteLLM proxy, vLLM, Ollama, Azure AI Foundry ...). "openrouter" uses
# the engine's OpenRouter route: real per-request cost (for the budget), provider
# routing, the ``reasoning`` object and reasoning_details kept across turns. An
# "openai" profile whose gateway is openrouter.ai is treated as "openrouter".
PROVIDERS = ("openai", "openrouter", "anthropic")

# Output-token cap per LLM request when the gateway is OpenRouter. Reasoning shares
# the output budget, so it must leave room for the visible reply and tool calls;
# without one OpenRouter reserves credit for the model's full output limit.
DEFAULT_MAX_TOKENS = 16_000
MIN_MAX_TOKENS = 2_000

DEFAULT_SETTINGS: dict[str, Any] = {
    "gateway_url": "",
    "api_key": "",
    "provider": "openai",
    "thinking_level": "high",
    "models": [],
    "default_model": "",
    "fetched_at": None,
    # OpenRouter provider slugs, e.g. "google-vertex/global, anthropic". Empty = auto.
    "provider_routing": "",
    # Max output tokens per model id, as the gateway's model list reports them.
    "model_limits": {},
    # Small-context model: sub-agents hand over to "<name> #2" before they overflow.
    "small_model": False,
}

_TIMEOUT = 15


class FetchError(Exception):
    pass


def public_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Settings as returned to the browser: the API key is never sent back."""
    data = {**DEFAULT_SETTINGS, **settings}
    key = data.pop("api_key") or ""
    data["api_key_set"] = bool(key)
    data["api_key_hint"] = f"…{key[-4:]}" if len(key) >= 8 else ""
    data["api_style"] = api_style(data)
    data.pop("model_limits", None)  # large and only used server-side
    return data


def new_profile(profile_id: str, name: str, data: dict[str, Any]) -> dict[str, Any]:
    """A saved LLM profile: one gateway + key + model list, under a display name."""
    base = {k: data[k] for k in DEFAULT_SETTINGS if k in data}
    return {**DEFAULT_SETTINGS, **base, "id": profile_id, "name": name}


def _models_url(gateway_url: str) -> str:
    base = gateway_url.rstrip("/")
    return f"{base}/models" if base.endswith("/v1") else f"{base}/v1/models"


def fetch_models(gateway_url: str, api_key: str, provider: str) -> list[str]:
    """List the model ids the gateway serves (``GET /v1/models``)."""
    return fetch_model_list(gateway_url, api_key, provider)[0]


def _completion_limit(item: dict[str, Any]) -> int | None:
    """OpenRouter reports ``top_provider.max_completion_tokens`` per model."""
    top = item.get("top_provider")
    value = top.get("max_completion_tokens") if isinstance(top, dict) else None
    return value if isinstance(value, int) and value > 0 else None


def fetch_model_list(
    gateway_url: str, api_key: str, provider: str
) -> tuple[list[str], dict[str, int]]:
    """Model ids the gateway serves, and each one's max output tokens when known."""
    if not gateway_url.startswith(("http://", "https://")):
        raise FetchError("Gateway URL must start with http:// or https://")
    headers = {"Accept": "application/json"}
    if provider == "anthropic":
        headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
    elif api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        resp = requests.get(_models_url(gateway_url), headers=headers, timeout=_TIMEOUT)
    except requests.RequestException as exc:
        raise FetchError(f"Could not reach the gateway: {exc.__class__.__name__}") from exc
    if resp.status_code in (401, 403):
        raise FetchError("The gateway rejected the API key")
    if resp.status_code >= 400:
        raise FetchError(f"The gateway answered HTTP {resp.status_code}")
    try:
        payload = resp.json()
    except ValueError as exc:
        raise FetchError("The gateway did not return JSON") from exc
    items = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        raise FetchError("Unexpected model list format")
    ids = sorted(
        {str(item.get("id")) for item in items if isinstance(item, dict) and item.get("id")}
    )
    if not ids:
        raise FetchError("The gateway returned no models")
    limits = {
        str(item["id"]): limit
        for item in items
        if isinstance(item, dict) and item.get("id") and (limit := _completion_limit(item))
    }
    return ids, limits


def is_openrouter_url(gateway_url: str | None) -> bool:
    host = (urlparse(gateway_url or "").hostname or "").lower()
    return host == "openrouter.ai" or host.endswith(".openrouter.ai")


def api_style(settings: dict[str, Any]) -> str:
    """The provider route a profile really uses (OpenRouter is detected by URL)."""
    provider = str(settings.get("provider") or "openai")
    if provider == "openai" and is_openrouter_url(settings.get("gateway_url")):
        return "openrouter"
    return provider


def litellm_model(settings: dict[str, Any], model: str) -> str:
    """The ``STRIX_LLM`` value for a model chosen from the gateway list."""
    provider = api_style(settings)
    return model if model.startswith(f"{provider}/") else f"{provider}/{model}"


def routing_slugs(text: str | None) -> list[str]:
    """Provider slugs from the free-text field: comma, space or newline separated."""
    raw = (text or "").replace(",", " ").split()
    return list(dict.fromkeys(item.strip() for item in raw if item.strip()))


def max_output_tokens(settings: dict[str, Any], model: str) -> int:
    """Hidden per-request output cap: the default, within the model's own limit."""
    try:
        wanted = int(os.environ.get("SENKO_LLM_MAX_TOKENS") or DEFAULT_MAX_TOKENS)
    except ValueError:
        wanted = DEFAULT_MAX_TOKENS
    wanted = max(wanted, MIN_MAX_TOKENS)
    limit = (settings.get("model_limits") or {}).get(model)
    return min(wanted, limit) if isinstance(limit, int) and limit > 0 else wanted


FAILOVER_ENV = "SENKO_LLM_FAILOVER"  # v0.9.0h


def failover_entry(settings: dict[str, Any], model: str) -> dict[str, Any] | None:
    """One backup profile for the engine's failover (v0.9.0h).

    The run's model when the backup profile lists it, else the backup's default model.
    """
    models = [str(m) for m in settings.get("models") or []]
    chosen = model if model in models else str(settings.get("default_model") or "")
    if not chosen:
        return None
    env = engine_env(settings, chosen)
    extra = json.loads(env["LLM_EXTRA_BODY"]) if env.get("LLM_EXTRA_BODY") else None
    return {
        "label": str(settings.get("name") or settings.get("id") or "backup"),
        "model": env["STRIX_LLM"],
        "api_key": env.get("LLM_API_KEY"),
        "api_base": env.get("LLM_API_BASE"),
        "extra_body": extra,
        "max_tokens": int(env["STRIX_LLM_MAX_TOKENS"]) if env.get("STRIX_LLM_MAX_TOKENS") else None,
    }


def failover_env(backups: list[dict[str, Any]], model: str) -> dict[str, str]:
    """``SENKO_LLM_FAILOVER`` for a run: the backup profiles in order (empty = no failover)."""
    entries = [e for e in (failover_entry(b, model) for b in backups) if e]
    return {FAILOVER_ENV: json.dumps(entries)} if entries else {}


def engine_env(settings: dict[str, Any], model: str) -> dict[str, str]:
    """Engine environment for one run on this profile and model."""
    effort = str(settings.get("thinking_level") or "high")
    env = {
        "STRIX_LLM": litellm_model(settings, model),
        "STRIX_REASONING_EFFORT": effort,
    }
    if settings.get("api_key"):
        env["LLM_API_KEY"] = str(settings["api_key"])
    if settings.get("gateway_url"):
        env["LLM_API_BASE"] = str(settings["gateway_url"])
    extra: dict[str, Any] = {}
    slugs = routing_slugs(settings.get("provider_routing"))
    if slugs:
        # Pin the upstream provider (same cache every turn); never fall back.
        extra["provider"] = {"only": slugs, "allow_fallbacks": False}
    if api_style(settings) == "openrouter":
        # OpenRouter's unified reasoning object, sent as is for every model.
        extra["reasoning"] = {"effort": effort}
        env["STRIX_LLM_MAX_TOKENS"] = str(max_output_tokens(settings, model))
    if extra:
        env["LLM_EXTRA_BODY"] = json.dumps(extra)
    if settings.get("small_model"):
        env["SENKO_SMALL_MODEL"] = "1"
    return env
