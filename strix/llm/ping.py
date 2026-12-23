"""Ping - Pong: one tiny request to the model, sent the way a run sends its requests.

Runs as its own process (``python -m strix.llm.ping``, see ``senko/api/conntest.py``): the
engine keeps the model connection in process-wide defaults, which must not leak into
the Senko API. The connection comes from the engine's environment variables
(``senko.api.llm.engine_env``), so the route, key, provider routing, thinking level and output
limit are the ones a run would use. Output: one line, ``RESULT_MARK`` + JSON.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
from typing import Any


RESULT_MARK = "SENKO_RESULT:"  # senko/api/conntest.py reads the line that starts with it
PING_SECONDS = 60
_SYSTEM = "This is a connection test. When the user says ping, answer with the single word: pong"


async def ping() -> dict[str, Any]:
    from agents.items import ItemHelpers  # noqa: PLC0415 - heavy imports, only in this process
    from agents.models.interface import ModelTracing  # noqa: PLC0415
    from openai.types.responses import ResponseOutputMessage  # noqa: PLC0415

    from strix.config import load_settings  # noqa: PLC0415
    from strix.config.models import (  # noqa: PLC0415
        StrixProvider,
        configure_sdk_model_defaults,
    )
    from strix.core.inputs import make_model_settings  # noqa: PLC0415
    from strix.interface.scan_setup import check_header_safe_credentials  # noqa: PLC0415

    settings = load_settings()
    check_header_safe_credentials(settings)
    configure_sdk_model_defaults(settings)
    llm = settings.llm
    name = str(llm.model or "")
    model = StrixProvider().get_model(name)
    request = make_model_settings(
        llm.reasoning_effort,
        model_name=name,
        request_timeout=PING_SECONDS,
        prompt_cache=False,
        extra_headers=llm.extra_headers,
        extra_body=llm.extra_body,
        has_tools=False,
    )
    started = time.monotonic()
    async with asyncio.timeout(PING_SECONDS):
        response = await model.get_response(
            system_instructions=_SYSTEM,
            input="ping",
            model_settings=request,
            tools=[],
            output_schema=None,
            handoffs=[],
            tracing=ModelTracing.DISABLED,
            previous_response_id=None,
            conversation_id=None,
            prompt=None,
        )
    elapsed = round((time.monotonic() - started) * 1000)
    text = "".join(
        ItemHelpers.extract_text(item) or ""
        for item in response.output
        if isinstance(item, ResponseOutputMessage)
    )
    return {
        "ok": True,
        "reply": text.strip()[:200],
        "ms": elapsed,
        "input_tokens": response.usage.input_tokens,
        "output_tokens": response.usage.output_tokens,
    }


def failure(exc: BaseException) -> dict[str, Any]:
    status = getattr(exc, "status_code", None)
    return {
        "ok": False,
        "error_type": type(exc).__name__,
        "status": status if isinstance(status, int) else None,
        "detail": str(exc).strip()[:2000],
    }


def main() -> None:
    try:
        result = asyncio.run(ping())
    except Exception as exc:  # noqa: BLE001 - every failure is the answer of the test
        result = failure(exc)
    sys.stdout.write(f"\n{RESULT_MARK}{json.dumps(result)}\n")


if __name__ == "__main__":
    main()
