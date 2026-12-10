"""STEP 6B: budget, OpenRouter provider routing, reasoning effort and reasoning_details."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from senko.api.llm import api_style, engine_env, max_output_tokens, routing_slugs
from senko.api.runs import build_run_spec
from strix.llm.reasoning_details import ReasoningDetailsStore


if TYPE_CHECKING:
    from pathlib import Path


_OPENROUTER = {
    "gateway_url": "https://openrouter.ai/api/v1",
    "api_key": "sk-or-1234",
    "provider": "openai",
    "thinking_level": "medium",
    "provider_routing": "google-vertex/global, anthropic",
    "model_limits": {"small/model": 4096},
}


def test_openrouter_gateway_uses_the_openrouter_route() -> None:
    assert api_style(_OPENROUTER) == "openrouter"
    assert api_style({**_OPENROUTER, "gateway_url": "http://litellm:4000/v1"}) == "openai"
    env = engine_env(_OPENROUTER, "google/gemini-3-pro")
    assert env["STRIX_LLM"] == "openrouter/google/gemini-3-pro"
    assert json.loads(env["LLM_EXTRA_BODY"]) == {
        "provider": {"only": ["google-vertex/global", "anthropic"], "allow_fallbacks": False},
        "reasoning": {"effort": "medium"},
    }
    assert int(env["STRIX_LLM_MAX_TOKENS"]) >= 2000


def test_empty_routing_omits_provider_and_other_gateways_get_no_reasoning_object() -> None:
    env = engine_env({**_OPENROUTER, "provider_routing": ""}, "m")
    assert "provider" not in json.loads(env["LLM_EXTRA_BODY"])
    plain = engine_env({**_OPENROUTER, "gateway_url": "http://gw/v1", "provider_routing": ""}, "m")
    assert "LLM_EXTRA_BODY" not in plain
    assert "STRIX_LLM_MAX_TOKENS" not in plain


def test_routing_slugs_and_max_tokens() -> None:
    assert routing_slugs("a, b\nc  a") == ["a", "b", "c"]
    assert max_output_tokens(_OPENROUTER, "small/model") == 4096
    assert max_output_tokens(_OPENROUTER, "big/model") >= 2000


def test_budget_becomes_max_budget(tmp_path: Path) -> None:
    target = {
        "name": "t",
        "scope": ["https://a.example"],
        "exclude": [],
        "guard_template": "strict",
        "run_level": "low",
    }
    run = {"id": "run_1", "max_turns": 150, "model": "m", "budget_usd": 2.5}
    spec = build_run_spec(target, run, _OPENROUTER, tmp_path)
    assert spec.argv[spec.argv.index("--max-budget") + 1] == "2.5"
    unlimited = build_run_spec(target, {**run, "budget_usd": 0}, _OPENROUTER, tmp_path)
    assert "--max-budget" not in unlimited.argv


def test_streamed_reasoning_details_are_sent_back_unmodified() -> None:
    store = ReasoningDetailsStore()
    base = {"id": "gen-1", "object": "chat.completion.chunk"}
    for delta, finish in (
        ({"reasoning_details": [{"type": "reasoning.text", "text": "a", "index": 0}]}, None),
        ({"reasoning_details": [{"type": "reasoning.text", "text": "b", "index": 0}]}, None),
        ({"reasoning_details": [{"type": "reasoning.text", "signature": "S", "index": 0}]}, None),
        ({"tool_calls": [{"index": 0, "id": "call_1", "function": {"name": "x"}}]}, None),
        ({}, "tool_calls"),
    ):
        store.observe_chunk(
            {**base, "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}
        )
    body = {
        "messages": [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "tool_calls": [{"id": "call_1", "type": "function"}]},
            {"role": "tool", "tool_call_id": "call_1", "content": "ok"},
        ]
    }
    assert store.attach(body) == 1
    assert body["messages"][1]["reasoning_details"] == [
        {"type": "reasoning.text", "text": "ab", "index": 0, "signature": "S"}
    ]


def test_non_streamed_message_is_kept_by_content() -> None:
    store = ReasoningDetailsStore()
    blocks = [{"type": "reasoning.encrypted", "data": "xyz", "index": 0}]
    store.observe_message({"role": "assistant", "content": "done", "reasoning_details": blocks})
    body = {"messages": [{"role": "assistant", "content": [{"type": "text", "text": "done"}]}]}
    store.attach(body)
    assert body["messages"][0]["reasoning_details"] == blocks
