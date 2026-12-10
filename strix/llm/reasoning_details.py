"""Keep OpenRouter ``reasoning_details`` across turns (Senko).

OpenRouter returns an assistant message's reasoning as ``reasoning_details``: an
ordered list of blocks (text with a signature, summaries, encrypted data) that
must be sent back unmodified on the same assistant message in later turns. That
keeps the model's reasoning continuous across tool calls (Claude, Gemini thought
signatures) and keeps the prompt prefix byte-identical so the provider cache
still hits. Neither LiteLLM nor the Agents SDK carries the field, so the
OpenRouter request/response hooks in :mod:`strix.config.models` use this store:

* responses: :meth:`ReasoningDetailsStore.observe_chunk` (streamed) or
  :meth:`ReasoningDetailsStore.observe_message` (non-streamed) remember each
  reply's blocks under its tool call ids (or its text when it has none);
* requests: :meth:`ReasoningDetailsStore.attach` puts them back on the matching
  assistant messages of the outgoing body.

Everything is in memory for the engine process; the store is bounded.
"""

from __future__ import annotations

import copy
import hashlib
import threading
from collections import OrderedDict
from typing import Any


_MAX_ENTRIES = 4_000
_MAX_PENDING = 256
# Fields of a streamed block that arrive in pieces and are joined in order.
_JOINED_FIELDS = ("text", "summary", "data")


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part["text"]
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    return ""


def _content_key(content: Any) -> str | None:
    text = _text_of(content).strip()
    if not text:
        return None
    return "c:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def merge_delta(blocks: list[dict[str, Any]], delta: list[Any]) -> None:
    """Fold one streamed ``delta.reasoning_details`` list into ``blocks``.

    Pieces of one block share its ``index``; their text fields are joined in
    arrival order and any other field (signature, id, format) is taken as sent.
    """
    for raw in delta:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        index = item.get("index")
        target = None
        if index is not None:
            target = next(
                (
                    b
                    for b in reversed(blocks)
                    if b.get("index") == index and b.get("type") == item.get("type")
                ),
                None,
            )
        if target is None:
            blocks.append(item)
            continue
        for key, value in item.items():
            if key in _JOINED_FIELDS and isinstance(value, str):
                previous = target.get(key)
                target[key] = (previous if isinstance(previous, str) else "") + value
            elif value is not None:
                target[key] = value


class _Pending:
    __slots__ = ("blocks", "content", "tool_ids")

    def __init__(self) -> None:
        self.blocks: list[dict[str, Any]] = []
        self.tool_ids: list[str] = []
        self.content: list[str] = []


class ReasoningDetailsStore:
    def __init__(self, max_entries: int = _MAX_ENTRIES) -> None:
        self._lock = threading.Lock()
        self._saved: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
        self._pending: OrderedDict[str, _Pending] = OrderedDict()
        self._max_entries = max_entries

    # -- responses ---------------------------------------------------------

    def _save(self, keys: list[str], blocks: list[dict[str, Any]]) -> None:
        if not keys or not blocks:
            return
        for key in keys:
            self._saved[key] = blocks
            self._saved.move_to_end(key)
        while len(self._saved) > self._max_entries:
            self._saved.popitem(last=False)

    def observe_message(self, message: Any) -> None:
        """A complete (non-streamed) assistant message from the response body."""
        if not isinstance(message, dict):
            return
        blocks = message.get("reasoning_details")
        if not isinstance(blocks, list) or not blocks:
            return
        keys = [
            str(call["id"])
            for call in message.get("tool_calls") or []
            if isinstance(call, dict) and call.get("id")
        ]
        if not keys:
            content_key = _content_key(message.get("content"))
            keys = [content_key] if content_key else []
        with self._lock:
            self._save(keys, copy.deepcopy(blocks))

    def observe_chunk(self, chunk: Any) -> None:
        """One raw stream chunk; the reply is saved when its finish_reason arrives."""
        if not isinstance(chunk, dict):
            return
        response_id = chunk.get("id")
        choices = chunk.get("choices")
        if not isinstance(response_id, str) or not isinstance(choices, list) or not choices:
            return
        choice: dict[str, Any] = choices[0] if isinstance(choices[0], dict) else {}
        raw_delta = choice.get("delta")
        delta: dict[str, Any] = raw_delta if isinstance(raw_delta, dict) else {}
        with self._lock:
            pending = self._pending.get(response_id)
            if pending is None:
                pending = self._pending[response_id] = _Pending()
                while len(self._pending) > _MAX_PENDING:
                    self._pending.popitem(last=False)
            details = delta.get("reasoning_details")
            if isinstance(details, list):
                merge_delta(pending.blocks, details)
            for call in delta.get("tool_calls") or []:
                if isinstance(call, dict) and call.get("id"):
                    pending.tool_ids.append(str(call["id"]))
            if isinstance(delta.get("content"), str):
                pending.content.append(delta["content"])
            if choice.get("finish_reason"):
                self._pending.pop(response_id, None)
                keys = list(pending.tool_ids)
                if not keys:
                    content_key = _content_key("".join(pending.content))
                    keys = [content_key] if content_key else []
                self._save(keys, pending.blocks)

    # -- requests ----------------------------------------------------------

    def lookup(self, message: dict[str, Any]) -> list[dict[str, Any]] | None:
        keys = [
            str(call["id"])
            for call in message.get("tool_calls") or []
            if isinstance(call, dict) and call.get("id")
        ]
        if not keys:
            content_key = _content_key(message.get("content"))
            keys = [content_key] if content_key else []
        with self._lock:
            for key in keys:
                blocks = self._saved.get(key)
                if blocks is not None:
                    return copy.deepcopy(blocks)
        return None

    def attach(self, body: dict[str, Any]) -> int:
        """Put saved blocks back on the body's assistant messages; returns how many."""
        messages = body.get("messages")
        if not isinstance(messages, list):
            return 0
        attached = 0
        for message in messages:
            if not isinstance(message, dict) or message.get("role") != "assistant":
                continue
            if message.get("reasoning_details"):
                continue
            blocks = self.lookup(message)
            if blocks:
                message["reasoning_details"] = blocks
                attached += 1
        return attached

    def clear(self) -> None:
        with self._lock:
            self._saved.clear()
            self._pending.clear()


reasoning_details_store = ReasoningDetailsStore()
