"""LLM gateway settings and model discovery."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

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
# gateway (OpenRouter, LiteLLM proxy, vLLM, Ollama, Azure AI Foundry ...).
PROVIDERS = ("openai", "anthropic")

DEFAULT_SETTINGS: dict[str, Any] = {
    "gateway_url": "",
    "api_key": "",
    "provider": "openai",
    "thinking_level": "high",
    "models": [],
    "default_model": "",
    "fetched_at": None,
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
    return ids


def litellm_model(settings: dict[str, Any], model: str) -> str:
    """The ``STRIX_LLM`` value for a model chosen from the gateway list."""
    provider = settings.get("provider") or "openai"
    return model if model.startswith(f"{provider}/") else f"{provider}/{model}"
