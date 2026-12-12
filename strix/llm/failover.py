"""LLM failover across backup profiles, with a circuit breaker (Senko v0.9.0h).

Senko passes the target's backup LLM profiles in ``SENKO_LLM_FAILOVER`` (a JSON list
of ``{label, model, api_key, api_base, extra_body, max_tokens}``, in order). The main
model is wrapped in :class:`FailoverModel`:

- An account failure (out of credit or quota, HTTP 402, a revoked or wrong key: 401 /
  403) opens the circuit of that endpoint at once for ``ACCOUNT_COOLDOWN`` seconds.
- Any other failure (5xx, timeouts, a dropped connection) counts; ``TRIP_AFTER``
  failures in a row open the circuit for ``FAILURE_COOLDOWN`` seconds. Below that the
  error goes back to the SDK's normal retry.
- A call goes to the first endpoint whose circuit is closed (the main model first).
  When an open circuit's cooldown has passed, the endpoint gets one trial call again
  (half-open); a success closes it.

The circuits live in this process, so every agent of the run shares them: one agent
discovering the dead key moves all of them. With every endpoint open the call uses
the one whose cooldown ends first, and its error reaches the engine as before (which
may pause the scan on an exhausted account).
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import threading
import time
from typing import TYPE_CHECKING, Any

from agents.models.interface import Model

from strix.llm.provider_errors import classify_provider_failure


if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    from agents.agent_output import AgentOutputSchemaBase
    from agents.handoffs import Handoff
    from agents.items import ModelResponse, TResponseInputItem, TResponseStreamEvent
    from agents.model_settings import ModelSettings
    from agents.models.interface import ModelTracing
    from agents.retry import ModelRetryAdvice, ModelRetryAdviceRequest
    from agents.tool import Tool
    from openai.types.responses.response_prompt_param import ResponsePromptParam


logger = logging.getLogger(__name__)

FAILOVER_ENV = "SENKO_LLM_FAILOVER"
TRIP_AFTER = 3
FAILURE_COOLDOWN = 300.0
ACCOUNT_COOLDOWN = 900.0
_ACCOUNT_STATUS = frozenset({401, 402, 403})


@dataclasses.dataclass
class Endpoint:
    """One model to call (an agent's own object) and the settings it needs."""

    label: str
    model: Model
    extra_body: dict[str, Any] | None = None
    max_tokens: int | None = None
    replace_settings: bool = False


@dataclasses.dataclass
class Circuit:
    """Health of one endpoint, shared by every agent of the run."""

    label: str
    failures: int = 0
    open_until: float = 0.0
    reason: str = ""


def backups_from_env() -> list[dict[str, Any]]:
    raw = os.environ.get(FAILOVER_ENV, "").strip()
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except ValueError:
        logger.warning("%s is not JSON; failover is off", FAILOVER_ENV)
        return []
    return [i for i in items if isinstance(i, dict) and i.get("model")][:3]


def _status(exc: BaseException) -> int | None:
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        found = getattr(current, "status_code", None)
        if isinstance(found, int):
            return found
        current = current.__cause__ or current.__context__
    return None


def account_failure(exc: BaseException) -> bool:
    """Out of credit / quota, or a key the provider refuses: retrying will not help."""
    return classify_provider_failure(exc) is not None or _status(exc) in _ACCOUNT_STATUS


def _transient(exc: BaseException) -> bool:
    """A failure that says the endpoint is unwell (not a bad request of ours)."""
    status = _status(exc)
    return status is None or status >= 500 or status in (408, 409, 429)


class Breaker:
    """The circuits of one run's endpoints (main first), shared by every agent."""

    def __init__(self, labels: list[str], clock: Callable[[], float] = time.monotonic):
        self.endpoints = [Circuit(label) for label in labels]
        self._clock = clock
        self._lock = threading.Lock()
        self.active = 0

    def pick(self) -> int:
        now = self._clock()
        with self._lock:
            for index, endpoint in enumerate(self.endpoints):
                if endpoint.open_until <= now:
                    self._switch(index)
                    return index
            index = min(range(len(self.endpoints)), key=lambda i: self.endpoints[i].open_until)
            self._switch(index)
            return index

    def _switch(self, index: int) -> None:
        if index != self.active:
            old, new = self.endpoints[self.active], self.endpoints[index]
            logger.warning(
                "LLM failover: %s -> %s%s",
                old.label,
                new.label,
                f" ({old.reason})" if old.reason and index > self.active else "",
            )
            self.active = index

    def success(self, index: int) -> None:
        with self._lock:
            endpoint = self.endpoints[index]
            endpoint.failures = 0
            endpoint.open_until = 0.0
            endpoint.reason = ""

    def failure(self, index: int, exc: BaseException) -> bool:
        """Record a failure; True when the endpoint's circuit opened (try the next one)."""
        with self._lock:
            endpoint = self.endpoints[index]
            if account_failure(exc):
                endpoint.open_until = self._clock() + ACCOUNT_COOLDOWN
                endpoint.reason = f"account: {str(exc)[:160]}"
                endpoint.failures = 0
                return True
            if not _transient(exc):
                return False
            endpoint.failures += 1
            if endpoint.failures >= TRIP_AFTER:
                endpoint.open_until = self._clock() + FAILURE_COOLDOWN
                endpoint.reason = f"{endpoint.failures} failures in a row: {str(exc)[:160]}"
                endpoint.failures = 0
                return True
            return False

    def has_other(self, index: int) -> bool:
        now = self._clock()
        return any(i != index and e.open_until <= now for i, e in enumerate(self.endpoints))


class FailoverModel(Model):
    """The main model plus backups behind a :class:`Breaker`."""

    def __init__(self, endpoints: list[Endpoint], breaker: Breaker) -> None:
        self.endpoints = endpoints
        self.breaker = breaker
        self.model = getattr(endpoints[0].model, "model", None)

    async def close(self) -> None:
        for endpoint in self.endpoints:
            await endpoint.model.close()

    def get_retry_advice(self, request: ModelRetryAdviceRequest) -> ModelRetryAdvice | None:
        return self.endpoints[self.breaker.active].model.get_retry_advice(request)

    @staticmethod
    def _settings(endpoint: Endpoint, settings: ModelSettings) -> ModelSettings:
        if not endpoint.replace_settings:
            return settings
        changes: dict[str, Any] = {"extra_body": dict(endpoint.extra_body or {}) or None}
        if endpoint.max_tokens:
            changes["max_tokens"] = endpoint.max_tokens
        return dataclasses.replace(settings, **changes)

    async def get_response(
        self,
        system_instructions: str | None,
        input: str | list[TResponseInputItem],  # noqa: A002
        model_settings: ModelSettings,
        tools: list[Tool],
        output_schema: AgentOutputSchemaBase | None,
        handoffs: list[Handoff],
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: ResponsePromptParam | None,
    ) -> ModelResponse:
        tried: set[int] = set()
        while True:
            index = self.breaker.pick()
            endpoint = self.endpoints[index]
            tried.add(index)
            try:
                response = await endpoint.model.get_response(
                    system_instructions,
                    input,
                    self._settings(endpoint, model_settings),
                    tools,
                    output_schema,
                    handoffs,
                    tracing,
                    previous_response_id=previous_response_id,
                    conversation_id=conversation_id,
                    prompt=prompt,
                )
            except Exception as exc:
                opened = self.breaker.failure(index, exc)
                if not opened or not self.breaker.has_other(index) or len(tried) > 4:
                    raise
                continue
            self.breaker.success(index)
            return response

    async def stream_response(
        self,
        system_instructions: str | None,
        input: str | list[TResponseInputItem],  # noqa: A002
        model_settings: ModelSettings,
        tools: list[Tool],
        output_schema: AgentOutputSchemaBase | None,
        handoffs: list[Handoff],
        tracing: ModelTracing,
        *,
        previous_response_id: str | None,
        conversation_id: str | None,
        prompt: ResponsePromptParam | None,
    ) -> AsyncIterator[TResponseStreamEvent]:
        tried: set[int] = set()
        while True:
            index = self.breaker.pick()
            endpoint = self.endpoints[index]
            tried.add(index)
            started = False
            try:
                async for event in endpoint.model.stream_response(
                    system_instructions,
                    input,
                    self._settings(endpoint, model_settings),
                    tools,
                    output_schema,
                    handoffs,
                    tracing,
                    previous_response_id=previous_response_id,
                    conversation_id=conversation_id,
                    prompt=prompt,
                ):
                    started = True
                    yield event
            except Exception as exc:
                opened = self.breaker.failure(index, exc)
                # Events already went out: the SDK retries the turn (on the next endpoint).
                if started or not opened or not self.breaker.has_other(index) or len(tried) > 4:
                    raise
                continue
            self.breaker.success(index)
            return


_BREAKER: Breaker | None = None
_BREAKER_LOCK = threading.Lock()


def wrap_main_model(main: Model, label: str, build: Callable[[dict[str, Any]], Model]) -> Model:
    """``main`` behind failover when the run has backups; ``build`` makes a backup model.

    One breaker per process: every agent's main model shares the circuits.
    """
    global _BREAKER  # noqa: PLW0603 - one breaker for the whole run
    backups = backups_from_env()
    if not backups:
        return main
    with _BREAKER_LOCK:
        endpoints = [Endpoint(label=label, model=main)]
        for item in backups:
            try:
                model = build(item)
            except Exception:  # noqa: BLE001 - a broken backup is skipped, not fatal
                logger.warning("LLM failover: backup %s unusable", item.get("label"), exc_info=True)
                continue
            endpoints.append(
                Endpoint(
                    label=str(item.get("label") or item["model"]),
                    model=model,
                    extra_body=item.get("extra_body") or None,
                    max_tokens=int(item["max_tokens"]) if item.get("max_tokens") else None,
                    replace_settings=True,
                )
            )
        if len(endpoints) == 1:
            return main
        labels = [e.label for e in endpoints]
        if _BREAKER is None or [c.label for c in _BREAKER.endpoints] != labels:
            _BREAKER = Breaker(labels)
        breaker = _BREAKER
    return FailoverModel(endpoints, breaker)


__all__ = [
    "FAILOVER_ENV",
    "Breaker",
    "Circuit",
    "Endpoint",
    "FailoverModel",
    "account_failure",
    "backups_from_env",
    "wrap_main_model",
]
